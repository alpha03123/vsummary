"""Pack 更新状态与受控重启调度。"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import re
import subprocess
import sys
from threading import Lock, Thread
import time

from markdown_it import MarkdownIt


RESTART_DELAY_SECONDS = 3
logger = logging.getLogger(__name__)
_schedule_lock = Lock()
_restart_scheduled = False


class ApplicationUpdateError(RuntimeError):
    """应用更新检查或调度失败。"""


def _source_notes(root: Path) -> list[dict[str, str]]:
    path = root / "CHANGELOG.md"
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8-sig")
    except (OSError, UnicodeError) as error:
        logger.warning("Cannot read local changelog: %s", error)
        return []

    # Respect fenced code blocks and stop each release at the next top-level section.
    lines = text.splitlines()
    tokens = MarkdownIt().parse(text)
    sections = [
        (token.map[0], token.map[1], tokens[index + 1].content.strip())
        for index, token in enumerate(tokens)
        if token.type == "heading_open" and token.level == 0 and token.tag == "h2" and token.map
    ]
    notes = []
    for index, (_, start, title) in enumerate(sections):
        end = sections[index + 1][0] if index + 1 < len(sections) else len(lines)
        version = title.strip("[]")
        if version.casefold() in {"unreleased", "未发布"}:
            version = "未发布"
        elif not re.fullmatch(r"v\d+(?:\.\d+){2,3}(?:-[a-z]+(?:\.\d+)?)?", version):
            continue
        body = "\n".join(lines[start:end]).strip()
        if body:
            notes.append({"version": version, "body": body})
        if len(notes) == 20:
            break
    return notes


def get_update_status(root: Path) -> dict[str, object]:
    """读取安装形态；仅 Pack 会访问远端 manifest。"""
    if not _is_pack_installation(root):
        version_file = root / "VERSION"
        version = version_file.read_text(encoding="utf-8-sig").strip() if version_file.is_file() else ""
        return {
            "installation_kind": "source",
            "current_version": version or "源码版",
            "release_notes": _source_notes(root),
            "variant": None,
            "update_available": False,
            "can_apply": False,
            "requires_full_package": False,
            "latest_version": None,
            "full_package_url": None,
            "message": "请在仓库根目录运行 git pull 拉取更新，然后重启应用。",
        }

    updater = _load_pack_updater(root)
    try:
        check = updater.check_for_update(root)
    except (OSError, ValueError, RuntimeError) as error:
        logger.warning("Pack update check failed: %s", error)
        try:
            installed = json.loads((root / "updater" / "installed.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            logger.exception("Cannot read installed.json, using VERSION for display")
            installed = {}
        return {
            "installation_kind": "pack",
            "current_version": installed.get("app_version") or (root / "VERSION").read_text(encoding="utf-8-sig").strip(),
            "variant": installed.get("variant"),
            "check_failed": True,
            "update_available": False,
            "can_apply": False,
            "requires_full_package": False,
            "message": (
                "无法获取有效的更新清单，请检查网络或代理设置后重试。"
                if isinstance(error, updater.ManifestError)
                else "无法读取更新信息，请检查安装目录中的版本文件和更新配置后重试。"
            ),
        }
    return {
        "installation_kind": "pack",
        "current_version": check.current_version,
        "variant": check.variant,
        "update_available": check.update_available,
        "can_apply": check.can_apply,
        "requires_full_package": check.requires_full_package,
        "latest_version": check.target_version,
        "full_package_url": check.full_package_url,
        "releases_url": check.releases_url,
        "release_notes": check.release_notes,
        "message": " ".join(check.messages),
    }


def schedule_update(*, root: Path, variant: str, container: object) -> int:
    """启动独立更新器，随后在固定倒计时后退出当前后端。"""
    global _restart_scheduled
    if _has_active_tasks(container):
        raise ApplicationUpdateError("存在正在处理的任务，请完成或取消后再更新。")
    with _schedule_lock:
        if _restart_scheduled:
            raise ApplicationUpdateError("更新重启已经安排，请等待应用退出。")
        launcher_path = root / "updater" / "apply_and_restart.py"
        if not launcher_path.is_file():
            raise ApplicationUpdateError("Pack 更新启动器缺失，请下载完整安装包。")
        log_path = root / "updater" / "update.log"
        try:
            _load_pack_updater(root).prepare_update(root, variant=variant)
            with log_path.open("a", encoding="utf-8") as log_file:
                subprocess.Popen(
                    [
                        sys.executable,
                        str(launcher_path),
                        "--root",
                        str(root),
                        "--wait-for-pid",
                        str(os.getpid()),
                        "--variant",
                        variant,
                        "--prepared",
                    ],
                    cwd=root,
                    close_fds=True,
                    creationflags=_background_process_flags(),
                    stdin=subprocess.DEVNULL,
                    stdout=log_file,
                    stderr=subprocess.STDOUT,
                )
        except Exception as error:
            raise ApplicationUpdateError(f"无法启动更新器：{error}") from error
        _restart_scheduled = True
    Thread(target=_exit_after_delay, daemon=True).start()
    return RESTART_DELAY_SECONDS


def _is_pack_installation(root: Path) -> bool:
    return all(
        path.is_file()
        for path in (
            root / "VERSION",
            root / "updater" / "installed.json",
            root / "updater" / "config.json",
            root / "runtime" / "python.exe",
        )
    )


def _background_process_flags() -> int:
    """让更新器脱离后端控制台，避免关闭终端时一并中断。"""
    return (
        getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        | getattr(subprocess, "DETACHED_PROCESS", 0)
        | getattr(subprocess, "CREATE_NO_WINDOW", 0)
    )


def _load_pack_updater(root: Path):
    root_text = str(root)
    if root_text not in sys.path:
        sys.path.insert(0, root_text)
    from updater import update

    return update


def _has_active_tasks(container: object) -> bool:
    tracker_names = (
        "generation_progress_tracker",
        "mindmap_progress_tracker",
        "video_download_progress_tracker",
        "model_download_progress_tracker",
        "chaoxing_import_progress_tracker",
        "knowledge_memory_progress_tracker",
    )
    trackers = [getattr(container, name, None) for name in tracker_names]
    rag_manager = getattr(container, "rag_model_manager", None)
    trackers.append(getattr(rag_manager, "progress_tracker", None))
    return any(getattr(tracker, "has_active_tasks", lambda: False)() for tracker in trackers if tracker is not None)


def _exit_after_delay() -> None:
    time.sleep(RESTART_DELAY_SECONDS)
    os._exit(0)
