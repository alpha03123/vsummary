from __future__ import annotations

import contextlib
import importlib.util
import io
from pathlib import Path
import tempfile
import threading
import time
import unittest


def _load_dev_start_module():
    script_path = Path(__file__).resolve().parents[4] / "scripts" / "dev_start.py"
    spec = importlib.util.spec_from_file_location("dev_start", script_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class DevStartTests(unittest.TestCase):
    def test_unified_logger_writes_clean_files_and_colors_severity(self) -> None:
        dev_start = _load_dev_start_module()
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = Path(tmp) / "logs"
            buf = io.StringIO()
            log = dev_start.UnifiedLogger(logs_dir, use_color=True)
            try:
                with contextlib.redirect_stdout(buf):
                    log.emit("backend", "INFO: ok")
                    log.emit("backend", "WARNING: something deprecated")
                    log.emit(
                        "backend",
                        'INFO: 127.0.0.1 - "GET /api/settings HTTP/1.1" 500 Internal Server Error',
                    )
                    log.emit("frontend", "\x1b[32mVITE ready\x1b[0m")
            finally:
                log.close()

            out = buf.getvalue()
            self.assertIn(dev_start.YELLOW, out)
            self.assertIn(dev_start.RED, out)

            combined = (logs_dir / "combined.log").read_text(encoding="utf-8")
            self.assertNotIn("\x1b[", combined)
            self.assertIn("[backend] INFO: ok", combined)
            self.assertIn("[frontend] VITE ready", combined)

            backend_log = (logs_dir / "backend.log").read_text(encoding="utf-8")
            self.assertIn("500 Internal Server Error", backend_log)

    def test_tail_file_streams_only_new_lines(self) -> None:
        dev_start = _load_dev_start_module()
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            err_file = tmp_path / "mysqld.err"
            err_file.write_text("old line\n", encoding="utf-8")
            start_offset = err_file.stat().st_size

            log = dev_start.UnifiedLogger(tmp_path / "logs", use_color=False)
            stop_event = threading.Event()
            thread = threading.Thread(
                target=dev_start._tail_file,
                args=(err_file, "mysql", log, stop_event, start_offset),
                daemon=True,
            )
            thread.start()
            try:
                with err_file.open("a", encoding="utf-8") as fh:
                    fh.write("new mysql warning\n")
                deadline = time.monotonic() + 3.0
                mysql_log = tmp_path / "logs" / "mysql.log"
                while time.monotonic() < deadline:
                    if mysql_log.is_file() and "new mysql warning" in mysql_log.read_text(
                        encoding="utf-8"
                    ):
                        break
                    time.sleep(0.05)
            finally:
                stop_event.set()
                thread.join(timeout=2)
                log.close()

            content = (tmp_path / "logs" / "mysql.log").read_text(encoding="utf-8")
            self.assertIn("new mysql warning", content)
            self.assertNotIn("old line", content)


if __name__ == "__main__":
    unittest.main()
