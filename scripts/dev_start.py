"""Unified CLI launcher and live log tracker for VSummary (backend + frontend + MySQL)."""

from __future__ import annotations

import argparse
import ctypes
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
ERROR_LINE_RE = re.compile(
    r"(?:\b(?:ERROR|CRITICAL|FATAL|Traceback|Exception)\b|\b\w*Error:|\[ERROR\]|\"\s+5\d\d\b)"
)
WARN_LINE_RE = re.compile(
    r"(?:\b(?:WARN|WARNING)\b|\b\w*Warning:|\[WARN(?:ING)?\]|\"\s+4\d\d\b)"
)

TAG_COLORS = {
    "launcher": "\x1b[36m",  # cyan
    "backend": "\x1b[32m",   # green
    "frontend": "\x1b[35m",  # magenta
    "mysql": "\x1b[33m",     # yellow
}
RED = "\x1b[31m"
YELLOW = "\x1b[33m"
RESET = "\x1b[0m"
DIM = "\x1b[2m"


def _enable_windows_ansi() -> bool:
    if not sys.stdout.isatty():
        return False
    if sys.platform != "win32":
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
            return True
    except Exception:
        pass
    return False


class UnifiedLogger:
    """Thread-safe multiplexer: colorized single-terminal output + rotating log files."""

    def __init__(self, logs_dir: Path, *, use_color: bool) -> None:
        self.logs_dir = logs_dir
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self._use_color = use_color
        self._lock = threading.Lock()
        self._combined = self._make_file_logger("vsummary.combined", logs_dir / "combined.log")
        self._per_source: dict[str, logging.Logger] = {
            "backend": self._make_file_logger("vsummary.backend", logs_dir / "backend.log"),
            "frontend": self._make_file_logger("vsummary.frontend", logs_dir / "frontend.log"),
            "mysql": self._make_file_logger("vsummary.mysql", logs_dir / "mysql.log"),
        }

    @staticmethod
    def _make_file_logger(name: str, path: Path) -> logging.Logger:
        logger = logging.getLogger(name)
        logger.setLevel(logging.INFO)
        logger.propagate = False
        for existing in list(logger.handlers):
            logger.removeHandler(existing)
            existing.close()
        handler = RotatingFileHandler(
            path, maxBytes=10 * 1024 * 1024, backupCount=5, encoding="utf-8"
        )
        handler.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
        logger.addHandler(handler)
        return logger

    def emit(self, tag: str, raw_line: str) -> None:
        text = raw_line.rstrip("\r\n")
        if not text:
            return
        clean = ANSI_RE.sub("", text)
        now_short = time.strftime("%H:%M:%S")
        with self._lock:
            if self._use_color:
                color = TAG_COLORS.get(tag, "")
                body = text
                if "\x1b[" not in text:
                    if ERROR_LINE_RE.search(clean):
                        body = f"{RED}{text}{RESET}"
                    elif WARN_LINE_RE.search(clean):
                        body = f"{YELLOW}{text}{RESET}"
                sys.stdout.write(f"{DIM}{now_short}{RESET} {color}[{tag:8}]{RESET} {body}\n")
            else:
                sys.stdout.write(f"{now_short} [{tag:8}] {clean}\n")
            sys.stdout.flush()
            self._combined.info("[%s] %s", tag, clean)
            source_logger = self._per_source.get(tag)
            if source_logger is not None:
                source_logger.info("%s", clean)

    def close(self) -> None:
        with self._lock:
            for logger in [self._combined, *self._per_source.values()]:
                for handler in list(logger.handlers):
                    handler.flush()
                    handler.close()
                    logger.removeHandler(handler)


def _discover_mysql_home(explicit: Path | None) -> tuple[Path, str]:
    if explicit is not None:
        return explicit, "argument"
    env_home = os.environ.get("VSUMMARY_MYSQL_HOME")
    if env_home:
        return Path(env_home), "VSUMMARY_MYSQL_HOME"

    mysqld = shutil.which("mysqld")
    if mysqld:
        candidate = Path(mysqld).resolve().parent.parent
        if (candidate / "share").is_dir():
            return candidate, "PATH"

    if sys.platform == "win32":
        program_files = os.environ.get("ProgramFiles")
        if program_files:
            mysql_root = Path(program_files) / "MySQL"
            if mysql_root.is_dir():
                for child in sorted(mysql_root.glob("MySQL Server *"), reverse=True):
                    if (child / "bin" / "mysqld.exe").is_file() and (child / "share").is_dir():
                        return child, "%ProgramFiles%"

    raise SystemExit(
        "[error] MySQL runtime not found. Install MySQL 8.4+ or set VSUMMARY_MYSQL_HOME."
    )


def _stream_process(proc: subprocess.Popen[str], tag: str, log: UnifiedLogger) -> None:
    assert proc.stdout is not None
    try:
        for line in proc.stdout:
            log.emit(tag, line)
    except ValueError:
        pass


def _tail_file(
    path: Path,
    tag: str,
    log: UnifiedLogger,
    stop_event: threading.Event,
    start_offset: int,
) -> None:
    offset = start_offset
    while not stop_event.is_set():
        try:
            if path.is_file():
                size = path.stat().st_size
                if size < offset:
                    offset = 0
                if size > offset:
                    with path.open("r", encoding="utf-8", errors="replace") as fh:
                        fh.seek(offset)
                        for line in fh:
                            log.emit(tag, line)
                        offset = fh.tell()
        except OSError:
            pass
        stop_event.wait(0.3)


def _wait_for_health(url: str, backend_proc: subprocess.Popen[str], timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if backend_proc.poll() is not None:
            return False
        try:
            with urllib.request.urlopen(url, timeout=1.5) as resp:
                if resp.status < 500:
                    return True
        except (urllib.error.URLError, TimeoutError, OSError):
            pass
        time.sleep(0.5)
    return False


def _stop_process(
    proc: subprocess.Popen[str] | None, *, name: str, log: UnifiedLogger, graceful: bool = False
) -> None:
    if proc is None or proc.poll() is not None:
        return
    try:
        if sys.platform == "win32":
            if graceful:
                proc.send_signal(signal.CTRL_BREAK_EVENT)
                try:
                    proc.wait(timeout=10)
                    return
                except subprocess.TimeoutExpired:
                    pass
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            proc.terminate()
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
    except OSError as exc:
        log.emit("launcher", f"warning: failed to stop {name}: {exc}")


def _install_cli(root: Path, cli_name: str) -> int:
    bin_dir = Path.home() / ".local" / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)

    if sys.platform == "win32":
        shim = bin_dir / f"{cli_name}.cmd"
        script_path = root / "scripts" / "dev_start.py"
        env_dir = Path(sys.executable).resolve().parent
        content = (
            "@echo off\r\n"
            "setlocal\r\n"
            f'set "PATH={env_dir};{env_dir / "Library" / "bin"};{env_dir / "Scripts"};%PATH%"\r\n'
            f'"{sys.executable}" "{script_path}" --root "{root}" %*\r\n'
        )
        existing = shim.read_bytes() if shim.is_file() else b""
        if existing != content.encode("utf-8"):
            shim.write_bytes(content.encode("utf-8"))
            print(f"[install-cli] Created {shim}")
        else:
            print(f"[install-cli] Already up to date: {shim}")

        import winreg

        bin_str = str(bin_dir)
        try:
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Environment",
                0,
                winreg.KEY_READ | winreg.KEY_WRITE,
            ) as key:
                try:
                    current_path, reg_type = winreg.QueryValueEx(key, "Path")
                except FileNotFoundError:
                    current_path, reg_type = "", winreg.REG_EXPAND_SZ
                entries = [p.strip() for p in current_path.split(";") if p.strip()]
                if not any(p.lower() == bin_str.lower() for p in entries):
                    new_path = f"{current_path};{bin_str}" if current_path else bin_str
                    winreg.SetValueEx(key, "Path", 0, reg_type, new_path)
                    # Broadcast WM_SETTINGCHANGE so new terminals pick it up immediately
                    ctypes.windll.user32.SendMessageTimeoutW(
                        0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, None
                    )
                    print(f"[install-cli] Added {bin_str} to user PATH (open a new terminal to use).")
                else:
                    print(f"[install-cli] {bin_str} is already in user PATH. Run `{cli_name}` directly.")
        except OSError as exc:
            print(f"[install-cli] Could not update registry PATH automatically: {exc}")
            print(f"[install-cli] Please add {bin_str} to your PATH manually.")
    else:
        shim = bin_dir / cli_name
        script_path = root / "scripts" / "dev_start.py"
        shim.write_text(
            f'#!/usr/bin/env bash\nexec "{sys.executable}" "{script_path}" --root "{root}" "$@"\n',
            encoding="utf-8",
        )
        shim.chmod(0o755)
        print(f"[install-cli] Created {shim}")
        path_entries = os.environ.get("PATH", "").split(":")
        if str(bin_dir) not in path_entries:
            print(f'[install-cli] Add `export PATH="$HOME/.local/bin:$PATH"` to your shell profile.')

    return 0


def _follow_logs(logs_dir: Path, lines: int = 50) -> int:
    combined = logs_dir / "combined.log"
    print(f"[logs] Directory: {logs_dir}")
    if not combined.is_file():
        print(f"[logs] No log file yet at {combined}. Start the app first.")
        return 1

    with combined.open("r", encoding="utf-8", errors="replace") as fh:
        all_lines = fh.readlines()
        for line in all_lines[-lines:]:
            sys.stdout.write(line)
        sys.stdout.flush()
        offset = fh.tell()

    print(f"[logs] Following {combined} (Ctrl+C to exit)...", flush=True)
    try:
        while True:
            if combined.is_file():
                size = combined.stat().st_size
                if size < offset:
                    offset = 0
                if size > offset:
                    with combined.open("r", encoding="utf-8", errors="replace") as fh:
                        fh.seek(offset)
                        for line in fh:
                            sys.stdout.write(line)
                        sys.stdout.flush()
                        offset = fh.tell()
            time.sleep(0.3)
    except KeyboardInterrupt:
        return 0


def main() -> int:
    repo_root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(
        description="Start VSummary backend, frontend, and live log stream in one CLI."
    )
    parser.add_argument("--root", type=Path, default=repo_root)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8001)
    parser.add_argument("--mysql-home", type=Path, default=None)
    parser.add_argument("--mysql-source", default="")
    parser.add_argument("--data-root", type=Path, default=None)
    parser.add_argument("--health-timeout", type=float, default=90.0)
    parser.add_argument("--backend-only", action="store_true")
    parser.add_argument(
        "--install-cli",
        nargs="?",
        const="vsummary",
        metavar="CMD_NAME",
        help="Register a global CLI command (default: vsummary) and exit.",
    )
    parser.add_argument(
        "--logs",
        action="store_true",
        help="Follow the combined log file (.vsummary/logs/combined.log) and exit.",
    )
    args = parser.parse_args()

    root = args.root.resolve()
    data_root = (args.data_root or (root / ".vsummary")).resolve()
    logs_dir = data_root / "logs"

    if args.install_cli:
        return _install_cli(root, args.install_cli)

    if args.logs:
        return _follow_logs(logs_dir)

    src_dir = root / "src"
    frontend_dir = src_dir / "frontend"
    mysql_home, discovered_source = _discover_mysql_home(args.mysql_home)
    mysql_source = args.mysql_source or discovered_source

    npm_bin = None
    if not args.backend_only:
        npm_bin = shutil.which("npm")
        if not npm_bin:
            raise SystemExit("[error] npm not found. Install Node.js 18+ first.")

    log = UnifiedLogger(logs_dir, use_color=_enable_windows_ansi())
    env = os.environ.copy()
    env.setdefault("PYTHONUNBUFFERED", "1")
    env.setdefault("VSUMMARY_DATA", str(data_root))
    env.setdefault("HF_HOME", str(data_root / "cache" / "huggingface"))
    env.setdefault("HUGGINGFACE_HUB_CACHE", str(data_root / "cache" / "huggingface" / "hub"))

    log.emit("launcher", f"MySQL runtime: {mysql_home} ({mysql_source})")
    log.emit("launcher", f"Data root:     {data_root}")
    log.emit("launcher", f"Logs dir:      {logs_dir}")

    # First-run check for freshly cloned machines: install frontend deps if missing
    if not args.backend_only and not (frontend_dir / "node_modules").is_dir():
        assert npm_bin is not None
        log.emit("launcher", "Frontend node_modules missing; running `npm install` ...")
        install_proc = subprocess.Popen(
            [npm_bin, "install"],
            cwd=str(frontend_dir),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
        _stream_process(install_proc, "frontend", log)
        if install_proc.wait() != 0:
            log.emit("launcher", "Frontend `npm install` failed.")
            log.close()
            return 1

    # Tail managed MySQL error log from current EOF so new entries appear live in this terminal
    mysqld_err = data_root / "mysql" / "logs" / "mysqld.err"
    mysql_start_offset = mysqld_err.stat().st_size if mysqld_err.is_file() else 0
    stop_tail = threading.Event()
    threading.Thread(
        target=_tail_file,
        args=(mysqld_err, "mysql", log, stop_tail, mysql_start_offset),
        daemon=True,
    ).start()

    log.emit("launcher", f"Starting backend on http://{args.host}:{args.port} ...")
    backend_cmd = [
        sys.executable,
        "-m",
        "backend.api.http.server",
        "--host",
        args.host,
        "--port",
        str(args.port),
        "--managed-mysql-home",
        str(mysql_home),
        "--managed-data-root",
        str(data_root),
    ]

    creationflags = subprocess.CREATE_NEW_PROCESS_GROUP if sys.platform == "win32" else 0
    backend_proc: subprocess.Popen[str] | None = None
    frontend_proc: subprocess.Popen[str] | None = None

    try:
        backend_proc = subprocess.Popen(
            backend_cmd,
            cwd=str(src_dir),
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
        threading.Thread(
            target=_stream_process, args=(backend_proc, "backend", log), daemon=True
        ).start()

        health_url = f"http://{args.host}:{args.port}/api/health"
        if not _wait_for_health(health_url, backend_proc, timeout=args.health_timeout):
            if backend_proc.poll() is not None:
                log.emit("launcher", f"Backend exited early with code {backend_proc.returncode}.")
                return backend_proc.returncode or 1
            log.emit(
                "launcher",
                f"Timed out waiting for {health_url} after {args.health_timeout:.0f}s.",
            )
            return 1

        log.emit("launcher", f"Backend ready:  http://{args.host}:{args.port}")

        if not args.backend_only:
            assert npm_bin is not None
            log.emit("launcher", "Starting frontend (http://127.0.0.1:4173) ...")
            frontend_proc = subprocess.Popen(
                [npm_bin, "run", "dev"],
                cwd=str(frontend_dir),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
            threading.Thread(
                target=_stream_process, args=(frontend_proc, "frontend", log), daemon=True
            ).start()

        log.emit("launcher", "All logs streaming here. Press Ctrl+C to stop.")

        while True:
            if backend_proc.poll() is not None:
                log.emit("launcher", f"Backend stopped (exit code {backend_proc.returncode}).")
                return backend_proc.returncode or 0
            if frontend_proc is not None and frontend_proc.poll() is not None:
                log.emit("launcher", f"Frontend stopped (exit code {frontend_proc.returncode}).")
                return frontend_proc.returncode or 0
            time.sleep(0.5)
    except KeyboardInterrupt:
        log.emit("launcher", "Stopping services...")
        return 0
    finally:
        stop_tail.set()
        _stop_process(frontend_proc, name="frontend", log=log, graceful=False)
        _stop_process(backend_proc, name="backend", log=log, graceful=True)
        log.close()


if __name__ == "__main__":
    raise SystemExit(main())
