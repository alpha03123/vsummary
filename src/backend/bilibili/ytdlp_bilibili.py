"""Bilibili 视频的 yt-dlp 解析与下载适配器。

把 Bilibili 的视频/合集 URL 解析为库内可处理的 ``LinkedSeries`` /
``LinkedVideo`` 模型，并提供基于 yt-dlp 子进程的视频下载能力。
下载流程包含 B 站反爬头（UA/Referer/Cookie）、代理规避与进度上报。
"""

from __future__ import annotations

from backend.shared.subprocess_cancellation import watch_process_cancellation

import asyncio
import logging
from collections import deque
from functools import partial
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Mapping, Protocol

import httpx

from backend.shared.bilibili_ytdlp import (
    BILIBILI_COOKIE_ENV,
    BILIBILI_USER_AGENT,
    build_yt_dlp_add_header_flags,
    build_yt_dlp_proxy_flags,
    load_bilibili_headers,
    parse_cookie_pairs,
    resolve_yt_dlp_proxy,
)
from backend.shared.filesystem import atomic_write_text
from backend.shared.ytdlp import run_with_cookie_fallback, temporary_cookie_file, is_format_unavailable, CookieRequiredError, request_sleep_flags
from backend.shared.request_pacing import RequestPacer
from backend.video_summary.library.linked_models import LinkedSeries, LinkedVideo
from backend.video_summary.library.models import BilibiliUrlInfoDTO

BILIBILI_COOKIE_REQUIRED_MESSAGE = "风控拦截，请配置cookie"
_BILIBILI_LOGIN_URL = "https://passport.bilibili.com/login"
_BILIBILI_DEFAULT_BROWSER_PORT = 9223
_BILIBILI_DOWNLOAD_FORMATS = (
    ("720p 30fps", "bv*[height<=720][fps<=30]+ba/b[height<=720][fps<=30]"),
    ("720p", "bv*[height<=720]+ba/b[height<=720]"),
    ("480p", "bv*[height<=480]+ba/b[height<=480]"),
    ("best", "b[ext=mp4]/best"),
)


def _capped_download_formats(max_height: int) -> tuple[tuple[str, str], ...]:
    if max_height <= 0:
        raise ValueError("max_height must be positive.")
    return (
        (f"{max_height}p", f"bv*[height<=?{max_height}]+ba/b[height<=?{max_height}]"),
        ("最低清晰度", "wv*+ba/w"),
    )


class ProgressReporter(Protocol):
    """下载进度的上报接口（Protocol）。

    由外部注入的 ``InMemoryProgressTracker`` 实现，通过 SSE 发送给前端。
    """

    def update(self, stage: str, progress: float | None = None, detail: str | None = None) -> None: ...
    def completed(self, detail: str | None = None) -> None: ...
    def failed(self, message: str) -> None: ...
    def cancelled(self, detail: str | None = None) -> None: ...
    def raise_if_cancelled(self) -> None: ...


class ProgressTracker(Protocol):
    """进度报告器的工厂端口（Protocol）。

    每次下载对应一个独立的 ``task_id``，创建对应的 ``ProgressReporter``。
    """

    def create_reporter(self, task_id: str) -> ProgressReporter: ...


class DownloadCancelled(RuntimeError):
    """下载被用户取消时抛出的异常。"""


class BilibiliCookieInitError(RuntimeError):
    """Bilibili Cookie 初始化失败。"""


class YtDlpBilibiliResolver:
    """Bilibili URL 解析器——把 B 站链接解析为 ``LinkedSeries`` 或 ``LinkedVideo``。

    同时支持合集（多 P 系列、UGC Season）与单视频两种 URL 形态；
    解析流程：

    1. 调用 yt-dlp extract_info 获取元数据（flat 模式，仅标题/ID/时长）；
    2. 若标题缺失或为纯 BV 号，额外调用 Bilibili view API 补全标题；
    3. 从 view API 的 pages / ugc_season 中重建完整的 ``LinkedVideo`` 列表。

    关键不变量：extractor 注入后不可变；view API 仅在标题缺失时触发。
    """

    def __init__(
        self,
        extractor: Callable[[str], dict[str, object]] | None = None,
        view_extractor: Callable[[str], dict[str, object]] | None = None,
        request_pacer: RequestPacer | None = None,
        cookie: str | None = None,
    ) -> None:
        self._extractor = extractor or partial(_extract_info, request_pacer=request_pacer, selected_cookie=cookie)
        self._view_extractor = view_extractor or partial(_extract_view_info, request_pacer=request_pacer, selected_cookie=cookie)

    async def resolve_series(self, url_info: BilibiliUrlInfoDTO) -> LinkedSeries:
        """将 Bilibili URL 解析为合集（LinkedSeries）。

        优先从 yt-dlp 的 ``entries`` 中获取视频列表；若 entries 为空或标题
        缺失（纯 BV 号），则调用 Bilibili view API 补全。

        Args:
            url_info: 包含归一化 URL 的 DTO。

        Returns:
            包含视频列表与系列元信息的 ``LinkedSeries``。
        """
        payload = await asyncio.to_thread(self._extractor, url_info.url)
        entries = [entry for entry in payload.get("entries", []) if isinstance(entry, dict)]
        should_fetch_view = not entries or _series_needs_view_titles(payload, entries) or any(
            _as_int(entry.get("duration")) <= 0 for entry in entries
        )
        view_bvid, view_payload = (
            await _resolve_view_payload(payload, url_info.url, self._view_extractor)
            if should_fetch_view
            else ("", {})
        )
        if not entries:
            entries = _entries_from_view_payload(view_bvid=view_bvid, view_payload=view_payload)
            if not entries:
                single = _linked_video_from_payload(payload, fallback_url=url_info.url)
                entries = [
                    {
                        "id": single.source_id,
                        "title": single.title,
                        "duration": single.duration_seconds,
                        "thumbnail": single.cover_url,
                        "webpage_url": single.source_url,
                    }
                ]
        title_overrides = _extract_title_overrides(view_payload, root_bvid=view_bvid)
        details = {(_extract_bvid(item), _extract_page(item)): item
            for item in _entries_from_view_payload(view_bvid=view_bvid, view_payload=view_payload)}
        entries = [{**entry, "duration": entry.get("duration") if _as_int(entry.get("duration")) > 0
            else details.get((_extract_bvid(entry), _extract_page(entry)), {}).get("duration")}
            for entry in entries]
        videos = [
            _linked_video_from_payload(
                _merge_entry_title(entry, title_overrides=title_overrides),
                fallback_url=url_info.url,
            )
            for entry in entries
        ]
        series_key = _safe_series_key(str(payload.get("id") or videos[0].video_id))
        series_title = _as_text(payload.get("title"))
        if _is_bvid_title(series_title):
            series_title = _extract_series_title(view_payload)
        source_url = _as_text(payload.get("webpage_url")) or url_info.url
        root_bvid = (
            view_bvid
            or _extract_bvid_from_text(_as_text(payload.get("id")))
            or _extract_bvid_from_text(_as_text(payload.get("display_id")))
        )
        if root_bvid and not _extract_bvid_from_text(source_url):
            source_url = _page_url(root_bvid, 1)
        return LinkedSeries(
            series_id=f"bilibili-{series_key}",
            title=series_title or videos[0].title,
            cover_url=_as_text(payload.get("thumbnail")),
            source_url=source_url,
            videos=videos,
        )

    async def resolve_single_video(self, url_info: BilibiliUrlInfoDTO) -> LinkedVideo:
        """将 Bilibili URL 解析为单个视频（LinkedVideo）。

        直接把 yt-dlp 返回的元数据映射为 ``LinkedVideo``，不触发 view API。

        Args:
            url_info: 包含归一化 URL 的 DTO。

        Returns:
            包含 BV 号、标题、时长、封面等信息的 ``LinkedVideo``。
        """
        payload = await asyncio.to_thread(self._extractor, url_info.url)
        return _linked_video_from_payload(payload, fallback_url=url_info.url)


class BilibiliDownloader:
    """Bilibili 视频下载器——通过 yt-dlp 子进程下载视频文件。

    下载策略（迭代演进到 v4）：
    - v1：无 User-Agent/Referer，B 站返回 412；
    - v2：加 UA/Referer/Cookie 头，但未关代理；
    - v3：加 ``--proxy ""``，但 Cookie 经 ``--add-header`` 注入会被 yt-dlp 的
      cookiejar 覆盖；
    - v4：Cookie 走 ``--cookies`` Netscape 文件，UA/Referer 走
      ``--add-header``；
    - v5：默认 720p/30fps 优先，下载失败后按清晰度降级重试；代理仅在
      ``BILIBILI_YTDLP_PROXY`` 显式配置时传给 yt-dlp。

    视频质量：优先 720p/30fps，失败后降级到 720p、480p、best。传入 ``max_height``
    （Cloud 用于节省带宽）时改为该高度以内的最佳清晰度，失败后降级到最低清晰度。
    """
    _PROGRESS_RE = re.compile(r"\[download\]\s+([\d.]+)%")

    def __init__(self, *, request_pacer: RequestPacer | None = None, cookie: str | None = None,
        max_height: int | None = None, quality: Callable[[], str] | None = None):
        self._request_pacer = request_pacer
        self._cookie = cookie
        self._formats = _BILIBILI_DOWNLOAD_FORMATS if max_height is None else _capped_download_formats(max_height)
        self._quality = quality if max_height is None else None

    def download(self, bvid: str, page: int, dest_dir: Path, reporter: ProgressReporter) -> Path:
        """同步下载单个 Bilibili 视频到指定目录。

        启动 yt-dlp 子进程，实时解析进度百分比并通过 ``reporter`` 上报；
        下载失败时收集最近 50 行输出拼入错误信息便于排错。

        Args:
            bvid: 视频的 BV 号。
            page: 分 P 页码（单 P 为 1）。
            dest_dir: 下载目标目录。
            reporter: 用于上报下载进度的报告器。

        Returns:
            下载完成的文件路径（``dest_dir`` 下第一个匹配 ``bvid.*`` 的文件）。

        Raises:
            DownloadCancelled: 下载过程中用户取消。
            RuntimeError: yt-dlp 退出码非 0 或下载完成后未找到输出文件。
        """
        dest_dir.mkdir(parents=True, exist_ok=True)
        stem = bvid if page == 1 else f"{bvid}_p{page}"
        url = f"https://www.bilibili.com/video/{bvid}"
        if page > 1:
            url = f"{url}?p={page}"
        output_template = str(dest_dir / f"{stem}.%(ext)s")
        headers = load_bilibili_headers(bvid)
        cookie = headers.pop("Cookie", "")

        def download(cookie: str) -> Path:
            reporter.raise_if_cancelled()
            with temporary_cookie_file(cookie, "bilibili.com") as cookie_file:
                return self._download_formats(dest_dir, stem, url, output_template, headers, cookie_file, reporter)
        try:
            return download(self._cookie) if self._cookie is not None else run_with_cookie_fallback(download, cookie)
        except DownloadCancelled as exc:
            reporter.cancelled(str(exc))
            raise
        except Exception as exc:
            reporter.failed(str(exc))
            raise

    def _download_formats(self, dest_dir: Path, stem: str, url: str, output_template: str,
        headers: dict[str, str], cookie_file: Path | None, reporter: ProgressReporter) -> Path:
        failures: list[str] = []
        formats = self._formats
        if self._quality:
            choice = self._quality()
            if choice == "best":
                formats = (("最高可用", "bv*+ba/b"),)
            elif choice != "720p":
                formats = _capped_download_formats({"480p": 480, "1080p": 1080}[choice])
        for index, (format_label, format_selector) in enumerate(formats):
            reporter.raise_if_cancelled()
            if self._request_pacer:
                self._request_pacer.wait(reporter.raise_if_cancelled)
            _remove_download_outputs(dest_dir, stem)
            reporter.update("download", 0.0 if index == 0 else None,
                f"开始下载（{format_label}）" if index == 0 else f"降级重试（{format_label}）")
            cmd = [sys.executable, "-m", "yt_dlp", "--ignore-config", "--no-playlist", "--format", format_selector,
                "--merge-output-format", "mp4", "--output", output_template, "--newline",
                # Overseas CDN mirrors (upos-sz-mirrorcosov) answer HTTP 567 to requests without a
                # Range header; chunked downloads send one on every request.
                "--http-chunk-size", "10M",
                *build_yt_dlp_proxy_flags(), *build_yt_dlp_add_header_flags(headers),
                *request_sleep_flags(self._request_pacer),
                *(["--cookies", str(cookie_file)] if cookie_file is not None else []), url]
            try:
                self._run_process(cmd, reporter)
            except DownloadCancelled:
                raise
            except RuntimeError as exc:
                if not is_format_unavailable(exc):
                    raise
                failures.append(f"{format_label}: {exc}")
                if index == len(formats) - 1:
                    raise RuntimeError("所有清晰度下载失败：\n" + "\n\n".join(failures)) from exc
                reporter.update("download", None, f"{format_label} 下载失败，尝试降级")
                continue
            candidates = _find_download_outputs(dest_dir, stem)
            if not candidates:
                raise RuntimeError(f"yt-dlp 下载完成但未找到输出文件：{stem}.*")
            reporter.completed(f"下载完成：{candidates[0].name}")
            return candidates[0]
        raise RuntimeError("No download formats configured.")

    def _run_process(self, cmd: list[str], reporter: ProgressReporter) -> None:
        process = None
        try:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            if process.stdout is None:
                raise RuntimeError("无法读取 yt-dlp 输出。")
            last_percent = -1.0
            recent_output: deque[str] = deque(maxlen=50)
            with watch_process_cancellation(process, lambda: _download_cancel_requested(reporter)) as cancelled:
                for line in process.stdout:
                    stripped_line = line.rstrip()
                    if stripped_line:
                        recent_output.append(stripped_line)
                    if _download_cancel_requested(reporter):
                        process.terminate()
                        raise DownloadCancelled("下载已取消")
                    match = self._PROGRESS_RE.search(stripped_line)
                    if match is None:
                        continue
                    percent = float(match.group(1))
                    if percent == last_percent:
                        continue
                    last_percent = percent
                    reporter.update("download", percent, f"下载中 {percent:.1f}%")
                process.wait()
                if cancelled.is_set():
                    raise DownloadCancelled("下载已取消")
            if process.returncode != 0:
                raise RuntimeError(_format_yt_dlp_failure(process.returncode, recent_output))
        except DownloadCancelled:
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
            raise

    async def download_async(self, bvid: str, page: int, dest_dir: Path, reporter: ProgressReporter) -> Path:
        """异步包装 ``download``，避免阻塞事件循环。

        Args:
            bvid: 视频的 BV 号。
            page: 分 P 页码。
            dest_dir: 下载目标目录。
            reporter: 下载进度报告器。

        Returns:
            下载完成的文件路径。
        """
        return await asyncio.to_thread(self.download, bvid, page, dest_dir, reporter)


class DrissionBilibiliCookieInitializer:
    """通过 DrissionPage 打开 Bilibili 登录页并写入 BILIBILI_COOKIE。"""

    def __init__(
        self,
        *,
        root_dir: Path,
        page_factory: Callable[[str, int], object] | None = None,
        login_url: str = _BILIBILI_LOGIN_URL,
        browser_port: int = _BILIBILI_DEFAULT_BROWSER_PORT,
        timeout_seconds: float = 300.0,
        poll_interval_seconds: float = 1.0,
    ) -> None:
        self._root_dir = root_dir
        self._page_factory = page_factory or _create_drission_page
        self._login_url = login_url
        self._browser_port = browser_port
        self._timeout_seconds = timeout_seconds
        self._poll_interval_seconds = poll_interval_seconds

    def init(self) -> bool:
        """打开 Bilibili 登录页，拿到登录 Cookie 后写入 .env 和当前进程环境。"""
        page = self._page_factory(str(self._root_dir / "data" / "bilibili" / "browser"), self._browser_port)
        try:
            _page_get(page, self._login_url)
            deadline = time.monotonic() + self._timeout_seconds
            while time.monotonic() <= deadline:
                cookie_header = _format_bilibili_cookie_header(_page_cookies(page))
                if _has_bilibili_login_cookie(cookie_header):
                    _write_dotenv_value(self._root_dir / ".env", BILIBILI_COOKIE_ENV, cookie_header)
                    os.environ[BILIBILI_COOKIE_ENV] = cookie_header
                    return True
                time.sleep(self._poll_interval_seconds)
            raise BilibiliCookieInitError("Bilibili 登录超时，未获取到 Cookie。")
        finally:
            _close_page(page)


def build_video_download_task_id(series_id: str, video_id: str) -> str:
    """生成下载任务的唯一 ID，格式为 ``"download/{series_id}/{video_id}"``。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。

    Returns:
        形如 ``"download/series-abc/video-xyz"`` 的任务 ID。
    """
    return f"download/{series_id}/{video_id}"


def _download_cancel_requested(reporter: ProgressReporter) -> bool:
    """检查 reporter 是否已触发取消信号。

    Args:
        reporter: 下载进度报告器。

    Returns:
        已取消则返回 ``True``，否则返回 ``False``。
    """
    try:
        reporter.raise_if_cancelled()
    except RuntimeError:
        return True
    return False


def _find_download_outputs(dest_dir: Path, stem: str) -> list[Path]:
    return [
        path
        for path in sorted(dest_dir.glob(f"{stem}.*"))
        if path.is_file() and not path.name.endswith(".part")
    ]


def _remove_download_outputs(dest_dir: Path, stem: str) -> None:
    for path in dest_dir.glob(f"{stem}.*"):
        if path.is_file():
            path.unlink(missing_ok=True)


def _format_yt_dlp_failure(returncode: int | None, recent_output: deque[str]) -> str:
    message = f"yt-dlp 退出码 {returncode}"
    if not recent_output:
        return message
    return f"{message}；最近输出：\n" + "\n".join(recent_output)


def _create_drission_page(user_data_dir: str, browser_port: int) -> object:
    try:
        from DrissionPage import Chromium, ChromiumOptions
    except ImportError as exc:
        raise BilibiliCookieInitError("当前 Python 环境缺少 DrissionPage，请先安装项目依赖。") from exc
    options = ChromiumOptions(read_file=False).set_local_port(browser_port).set_user_data_path(user_data_dir)
    browser_path = _resolve_default_browser_path()
    if browser_path:
        options.set_browser_path(browser_path)
    browser = Chromium(addr_or_opts=options)
    return _DrissionPageSession(browser, browser.latest_tab)


def _resolve_default_browser_path(*, exists: Callable[[Path], bool] | None = None) -> str | None:
    path_exists = exists or Path.exists
    program_files = [os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)")]
    browser_candidates = [
        ("Google", "Chrome", "Application", "chrome.exe"),
        ("Microsoft", "Edge", "Application", "msedge.exe"),
    ]
    for parts in browser_candidates:
        for base_dir in [path for path in program_files if path]:
            candidate = Path(base_dir).joinpath(*parts)
            if path_exists(candidate):
                return str(candidate)
    return None


class _DrissionPageSession:
    def __init__(self, browser: object, page: object) -> None:
        self._browser = browser
        self._page = page

    def get(self, url: str) -> None:
        self._page.get(url)

    def cookies(self, *, all_domains: bool = True, all_info: bool = False) -> list[Mapping[str, object]]:
        return self._page.cookies(all_domains=all_domains, all_info=all_info)

    def quit(self) -> None:
        self._browser.quit()


def _page_get(page: object, url: str) -> None:
    getter = getattr(page, "get", None)
    if getter is None:
        raise BilibiliCookieInitError("DrissionPage 页面对象缺少 get 方法。")
    getter(url)


def _page_cookies(page: object) -> list[Mapping[str, object]]:
    cookies = getattr(page, "cookies", None)
    if cookies is not None:
        try:
            return cookies(all_domains=True, all_info=False)
        except TypeError:
            return cookies()
    get_cookies = getattr(page, "get_cookies", None)
    if get_cookies is not None:
        return get_cookies(as_dict=False)
    raise BilibiliCookieInitError("DrissionPage 页面对象缺少 cookies 方法。")


def _close_page(page: object) -> None:
    for name in ("quit", "close"):
        method = getattr(page, name, None)
        if method is not None:
            method()
            return


def _format_bilibili_cookie_header(cookies: list[Mapping[str, object]]) -> str:
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for cookie in cookies:
        domain = str(cookie.get("domain", "")).lower()
        if "bilibili.com" not in domain:
            continue
        name = str(cookie.get("name", "")).strip()
        value = str(cookie.get("value", "")).strip()
        if not name or name in seen:
            continue
        seen.add(name)
        pairs.append((name, value))
    return "; ".join(f"{name}={value}" for name, value in pairs)


def _has_bilibili_login_cookie(cookie_header: str) -> bool:
    names = {name for name, _ in parse_cookie_pairs(cookie_header)}
    return "SESSDATA" in names


def _write_dotenv_value(dotenv_path: Path, key: str, value: str) -> None:
    lines = dotenv_path.read_text(encoding="utf-8").splitlines() if dotenv_path.exists() else []
    next_lines: list[str] = []
    replaced = False
    for raw_line in lines:
        if not raw_line.strip() or raw_line.lstrip().startswith("#") or "=" not in raw_line:
            next_lines.append(raw_line)
            continue
        raw_key, _ = raw_line.split("=", 1)
        if raw_key.strip() == key:
            next_lines.append(f"{key}={value}")
            replaced = True
        else:
            next_lines.append(raw_line)
    if not replaced:
        next_lines.append(f"{key}={value}")
    atomic_write_text(dotenv_path, "\n".join(next_lines).rstrip() + "\n")


class BackgroundBilibiliDownloadStarter:
    """后台 Bilibili 下载启动器——创建 asyncio 后台任务执行下载。

    下载在后台线程中运行（通过 ``asyncio.to_thread``），不阻塞调用方；
    返回一个可被前端通过 SSE 订阅进度的 ``task_id``。
    """
    def __init__(
        self,
        *,
        root_dir: Path,
        downloader: BilibiliDownloader,
        progress_tracker: ProgressTracker,
        on_downloaded: Callable[[str, str, Path], None] | None = None,
    ) -> None:
        self._root_dir = root_dir
        self._downloader = downloader
        self._progress_tracker = progress_tracker
        self._on_downloaded = on_downloaded

    def start(self, *, series_id: str, video_id: str, bvid: str, page: int) -> str:
        """在后台启动指定 Bilibili 视频的下载。

        创建 asyncio 后台任务；成功返回 ``task_id``，失败由 reporter 上报。

        Args:
            series_id: 系列 ID。
            video_id: 视频 ID。
            bvid: 视频的 BV 号。
            page: 分 P 页码。

        Returns:
            可被前端订阅的下载任务 ID。
        """
        task_id = build_video_download_task_id(series_id, video_id)
        reporter = self._progress_tracker.create_reporter(task_id)
        dest_dir = self._root_dir / "data" / "downloads" / series_id / video_id

        async def _run() -> None:
            try:
                path = await self._downloader.download_async(bvid, page, dest_dir, reporter)
                if self._on_downloaded is not None:
                    self._on_downloaded(series_id, video_id, path)
                else:
                    raise RuntimeError("A download sink is required; refusing to persist media outside BlobStore.")
            except Exception as error:
                reporter.failed(str(error))

        asyncio.create_task(_run())
        return task_id

    def start_video(self, *, series_id: str, video) -> str:
        """从 ``LinkedVideo`` 对象提取字段后启动后台下载。

        Args:
            series_id: 系列 ID。
            video: 包含 ``bvid``、``page``、``video_id`` 的 ``LinkedVideo``。

        Returns:
            下载任务 ID。
        """
        return self.start(
            series_id=series_id,
            video_id=video.video_id,
            bvid=video.source_id,
            page=video.item_index,
        )


class BilibiliLinkedVideoDownloadStarter:
    """Bilibili 专用下载启动器的适配层。

    校验 ``video.provider == "bilibili"`` 后委托给
    ``BackgroundBilibiliDownloadStarter``。
    """

    def __init__(self, starter: BackgroundBilibiliDownloadStarter) -> None:
        self._starter = starter

    def start(self, *, series_id: str, video) -> str:
        """根据 provider 路由到 Bilibili 下载启动器。

        Args:
            series_id: 系列 ID。
            video: 链接型视频对象。

        Returns:
            下载任务 ID。

        Raises:
            RuntimeError: provider 不是 ``"bilibili"``。
        """
        if video.provider != "bilibili":
            raise RuntimeError(f"unsupported linked video provider '{video.provider}'")
        return self._starter.start_video(series_id=series_id, video=video)


class CompositeLinkedVideoDownloadStarter:
    """多 provider 下载的复合启动器——按 ``video.provider`` 分发到对应启动器。

    同时支持 Bilibili、Chaoxing 等多种外部来源；新的 provider 只需在
    ``starters`` 字典中注册即可。
    """

    def __init__(self, starters: dict[str, object]) -> None:
        self._starters = starters

    def start(self, *, series_id: str, video) -> str:
        """根据 ``video.provider`` 路由到对应的下载启动器。

        Args:
            series_id: 系列 ID。
            video: 链接型视频对象。

        Returns:
            下载任务 ID。

        Raises:
            RuntimeError: provider 在 ``starters`` 中未注册。
        """
        starter = self._starters.get(video.provider)
        if starter is None:
            raise RuntimeError(f"unsupported linked video provider '{video.provider}'")
        return starter.start(series_id=series_id, video=video)


def _extract_info(url: str, *, request_pacer: RequestPacer | None = None, selected_cookie: str | None = None) -> dict[str, object]:
    """通过 yt-dlp 提取 Bilibili URL 的元数据（flat 模式，不下载）。

    使用 ``extract_flat: "in_playlist"`` 仅获取合集下的标题、ID、时长等
    元信息，不递归下载每个视频的完整信息。

    Args:
        url: Bilibili 视频或合集 URL。

    Returns:
        yt-dlp 返回的元数据字典。

    Raises:
        RuntimeError: yt-dlp 返回的不是有效 dict。
    """
    from yt_dlp import YoutubeDL

    bvid = _extract_bvid_from_text(url)
    headers = load_bilibili_headers(bvid)
    if not bvid:
        headers["Referer"] = "https://www.bilibili.com/"
    cookie = headers.pop("Cookie", "")
    options = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "http_headers": headers,
        "sleep_interval_requests": request_pacer.interval_seconds if request_pacer else 0,
    }
    proxy = resolve_yt_dlp_proxy()
    if proxy is not None:
        options["proxy"] = proxy
    def extract(cookie: str):
        if request_pacer:
            request_pacer.wait()
        with temporary_cookie_file(cookie, "bilibili.com") as cookie_file:
            attempt_options = dict(options)
            if cookie_file is not None:
                attempt_options["cookiefile"] = str(cookie_file)
            with YoutubeDL(attempt_options) as ydl:
                return ydl.extract_info(url, download=False)
    payload = extract(selected_cookie) if selected_cookie is not None else run_with_cookie_fallback(extract, cookie)
    if not isinstance(payload, dict):
        raise RuntimeError("yt-dlp 未返回有效元数据。")
    return payload


def _extract_view_info(bvid: str, *, request_pacer: RequestPacer | None = None, selected_cookie: str | None = None) -> dict[str, object]:
    """调用 Bilibili View API 获取视频的详细信息。

    显式 ``proxy=None`` 避免境内 API 的 TLS 代理握手失败（
    SSL: UNEXPECTED_EOF_WHILE_READING）。

    Args:
        bvid: 视频的 BV 号。

    Returns:
        View API 响应中的 ``data`` 字段。

    Raises:
        RuntimeError: API 返回异常（code != 0 或 data 无效）。
    """
    headers = load_bilibili_headers(bvid)
    cookie = headers.pop("Cookie", "")
    def extract(cookie: str):
        attempt_headers = {**headers, **({"Cookie": cookie} if cookie else {})}
        if request_pacer:
            request_pacer.wait()
        response = httpx.get("https://api.bilibili.com/x/web-interface/view",
            params={"bvid": bvid}, headers=attempt_headers, timeout=20)
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict) and payload.get("code") == -101:
            raise CookieRequiredError("Bilibili view API requires login.")
        return payload
    payload = extract(selected_cookie) if selected_cookie is not None else run_with_cookie_fallback(extract, cookie)
    if not isinstance(payload, dict) or payload.get("code") != 0:
        raise RuntimeError(f"Bilibili view API 返回异常：{payload.get('message') if isinstance(payload, dict) else payload}")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("Bilibili view API 未返回有效 data。")
    return data


async def _resolve_view_payload(
    payload: dict[str, object],
    fallback_url: str,
    view_extractor: Callable[[str], dict[str, object]],
) -> tuple[str, dict[str, object]]:
    """从 yt-dlp 元数据中提取 BV 号并异步调用 View API 补全详情。

    Args:
        payload: yt-dlp 返回的元数据。
        fallback_url: 提取 BV 号失败时用于正则匹配的备选 URL。
        view_extractor: 调 View API 的回调。

    Returns:
        ``(bvid, view_data)`` 元组；BV 号提取失败则返回 ``("", {})``。
    """
    try:
        bvid = _extract_bvid(payload)
    except ValueError:
        bvid = _extract_bvid_from_entries(payload) or _extract_bvid_from_text(fallback_url)
        if not bvid:
            return "", {}
    try:
        return bvid, await asyncio.to_thread(view_extractor, bvid)
    except CookieRequiredError:
        raise
    except (httpx.HTTPError, RuntimeError, ValueError) as error:
        # The View API only adds season/part details; Bilibili throttles it (HTTP 412) much sooner
        # than yt-dlp's own extraction. Losing it must not fail the import: fall back to the single
        # video yt-dlp already described.
        logging.getLogger(__name__).warning("Bilibili View API unavailable for %s, importing as a single video: %s", bvid, error)
        return bvid, {}


def _linked_video_from_payload(payload: dict[str, object], *, fallback_url: str) -> LinkedVideo:
    """将 yt-dlp 的元数据 dict 映射为 ``LinkedVideo`` 对象。

    自动从 ``id``/``display_id``/``webpage_url``/``url`` 中提取 BV 号，
    从 ``page_number``/``playlist_index``/URL 中提取分 P 页码。

    Args:
        payload: yt-dlp 返回的元数据字典。
        fallback_url: 提取 URL 失败时的备选地址。

    Returns:
        结构化的 ``LinkedVideo`` 对象。
    """
    bvid = _extract_bvid(payload)
    page = _extract_page(payload)
    source_url = _as_text(payload.get("webpage_url")) or _as_text(payload.get("url")) or fallback_url
    if source_url.startswith("//"):
        source_url = f"https:{source_url}"
    if not source_url.startswith("http"):
        source_url = f"https://www.bilibili.com/video/{bvid}"
    if page > 1 and "?" not in source_url:
        source_url = f"{source_url}?p={page}"
    return LinkedVideo(
        source_id=bvid,
        item_index=page,
        title=_as_text(payload.get("title")) or bvid,
        cover_url=_as_text(payload.get("thumbnail")),
        duration_seconds=_as_int(payload.get("duration")),
        source_url=source_url,
    )


def _series_needs_view_titles(payload: dict[str, object], entries: list[dict[str, object]]) -> bool:
    """判断是否需要调用 View API 补全标题。

    当 yt-dlp 返回的标题是纯 BV 号或任意 entry 缺少标题时触发。

    Args:
        payload: yt-dlp 元数据。
        entries: 已解析的视频条目列表。

    Returns:
        需要补全标题则返回 ``True``。
    """
    if _is_bvid_title(_as_text(payload.get("title"))):
        return True
    return any(not _as_text(entry.get("title")) or _is_bvid_title(_as_text(entry.get("title"))) for entry in entries)


def _entries_from_view_payload(*, view_bvid: str, view_payload: dict[str, object]) -> list[dict[str, object]]:
    """从 View API 返回的 data 中重建视频条目列表。

    优先从 ``ugc_season.sections.episodes`` 提取，回退到 ``pages`` 数组。

    Args:
        view_bvid: 根 BV 号。
        view_payload: View API 返回的 data 字典。

    Returns:
        标准化的条目列表（每项含 id/title/page_number/duration/thumbnail/webpage_url）。
    """
    season = view_payload.get("ugc_season")
    if isinstance(season, dict):
        entries = _entries_from_ugc_season(season)
        if entries:
            return entries

    pages = view_payload.get("pages")
    if not isinstance(pages, list) or not view_bvid:
        return []
    entries: list[dict[str, object]] = []
    for item in pages:
        if not isinstance(item, dict):
            continue
        page = _as_positive_int(item.get("page"), 1)
        entries.append(
            {
                "id": view_bvid,
                "title": _as_text(item.get("part")) or _as_text(view_payload.get("title")) or view_bvid,
                "page_number": page,
                "duration": _as_int(item.get("duration")),
                "thumbnail": _as_text(view_payload.get("pic")) or _as_text(view_payload.get("thumbnail")),
                "webpage_url": _page_url(view_bvid, page),
            }
        )
    return entries


def _format_episode_page_title(episode_title: str, part_title: str, page: int, bvid: str) -> str:
    if not episode_title or episode_title == bvid:
        return part_title or f"{bvid} (P{page})"
    if part_title and part_title != episode_title:
        return f"{episode_title} - {part_title}"
    return f"{episode_title} (P{page})"


def _entries_from_ugc_season(season: dict[str, object]) -> list[dict[str, object]]:
    """从 UGC Season 对象中提取所有分集信息。

    遍历 ``sections → episodes`` 两级结构，提取每集的 BV 号、标题、
    时长、封面；若单集包含多 P（``pages``），展开为各分 P 条目。

    Args:
        season: View API 返回的 ``ugc_season`` 字典。

    Returns:
        标准化条目列表；不包含 BV 号的条目会被跳过。
    """
    sections = season.get("sections")
    if not isinstance(sections, list):
        return []
    entries: list[dict[str, object]] = []
    for section in sections:
        if not isinstance(section, dict):
            continue
        episodes = section.get("episodes")
        if not isinstance(episodes, list):
            continue
        for episode in episodes:
            if not isinstance(episode, dict):
                continue
            bvid = _as_text(episode.get("bvid"))
            if not bvid:
                continue
            episode_title = _as_text(episode.get("title")) or bvid
            arc = episode.get("arc") if isinstance(episode.get("arc"), dict) else {}
            page = episode.get("page") if isinstance(episode.get("page"), dict) else {}
            thumbnail = _as_text(episode.get("cover")) or _as_text(arc.get("pic"))
            pages = [item for item in (episode.get("pages") or []) if isinstance(item, dict)]
            if len(pages) > 1:
                for item in pages:
                    page_num = _as_positive_int(item.get("page"), 1)
                    entries.append(
                        {
                            "id": bvid,
                            "title": _format_episode_page_title(
                                episode_title, _as_text(item.get("part")), page_num, bvid
                            ),
                            "page_number": page_num,
                            "duration": _as_int(item.get("duration")),
                            "thumbnail": thumbnail,
                            "webpage_url": _page_url(bvid, page_num),
                        }
                    )
                continue
            page_item = pages[0] if pages else page
            page_num = _as_positive_int(page_item.get("page"), 1)
            entries.append(
                {
                    "id": bvid,
                    "title": episode_title,
                    "page_number": page_num,
                    "duration": _as_int(episode.get("duration") or page_item.get("duration") or arc.get("duration")),
                    "thumbnail": thumbnail,
                    "webpage_url": _page_url(bvid, page_num),
                }
            )
    return entries


def _merge_entry_title(
    entry: dict[str, object],
    *,
    title_overrides: dict[tuple[str, int], str],
) -> dict[str, object]:
    """用 View API 补全的标题覆盖 yt-dlp 条目中的标题。

    Args:
        entry: yt-dlp 元数据条目。
        title_overrides: 从 ``_extract_title_overrides`` 得到的
            ``(bvid, page) → title`` 映射。

    Returns:
        标题已覆盖的新条目 dict；若无匹配的覆盖则返回原条目。
    """
    bvid = _extract_bvid(entry)
    page = _extract_page(entry)
    override = title_overrides.get((bvid, page)) or (title_overrides.get((bvid, 1)) if page == 1 else None)
    if not override:
        return entry
    return {**entry, "title": override}


def _extract_title_overrides(view_payload: dict[str, object], *, root_bvid: str) -> dict[tuple[str, int], str]:
    """从 View API 的 pages/ugc_season 中提取标题覆盖映射。

    Args:
        view_payload: View API 返回的 data 字典。
        root_bvid: 根 BV 号。

    Returns:
        ``{(bvid, page): title}`` 映射字典。
    """
    overrides: dict[tuple[str, int], str] = {}
    root_bvid = _as_text(view_payload.get("bvid")) or root_bvid
    pages = view_payload.get("pages")
    if isinstance(pages, list):
        for item in pages:
            if not isinstance(item, dict):
                continue
            page = _as_positive_int(item.get("page"), 1)
            title = _as_text(item.get("part"))
            if root_bvid and title:
                overrides[(root_bvid, page)] = title

    season = view_payload.get("ugc_season")
    if isinstance(season, dict):
        sections = season.get("sections")
        if isinstance(sections, list):
            for section in sections:
                if not isinstance(section, dict):
                    continue
                episodes = section.get("episodes")
                if not isinstance(episodes, list):
                    continue
                for episode in episodes:
                    if not isinstance(episode, dict):
                        continue
                    bvid = _as_text(episode.get("bvid"))
                    title = _as_text(episode.get("title"))
                    if not bvid:
                        continue
                    ep_pages = [item for item in (episode.get("pages") or []) if isinstance(item, dict)]
                    if len(ep_pages) > 1:
                        for item in ep_pages:
                            page = _as_positive_int(item.get("page"), 1)
                            overrides[(bvid, page)] = _format_episode_page_title(
                                title or bvid, _as_text(item.get("part")), page, bvid
                            )
                    elif title:
                        overrides.setdefault((bvid, 1), title)
    return overrides


def _page_url(bvid: str, page: int) -> str:
    """根据 BV 号和分 P 页码构造 Bilibili 视频页面 URL。

    Args:
        bvid: 视频 BV 号。
        page: 分 P 页码，1 时不追加 ``?p=``。

    Returns:
        形如 ``"https://www.bilibili.com/video/BVxxx"`` 或带 ``?p=N`` 的 URL。
    """
    url = f"https://www.bilibili.com/video/{bvid}"
    return f"{url}?p={page}" if page > 1 else url


def _extract_series_title(view_payload: dict[str, object]) -> str:
    """从 View API 数据中提取系列（合集）标题。

    优先取 ``ugc_season.title``，回退到顶层 ``title``。

    Args:
        view_payload: View API 返回的 data 字典。

    Returns:
        系列标题字符串；若均无则返回空字符串。
    """
    season = view_payload.get("ugc_season")
    if isinstance(season, dict):
        title = _as_text(season.get("title"))
        if title:
            return title
    return _as_text(view_payload.get("title"))


def _extract_bvid(payload: dict[str, object]) -> str:
    """从 yt-dlp 元数据中提取 Bilibili BV 号。

    依次在 ``id``、``display_id``、``webpage_url``、``url`` 字段中
    用正则匹配 BV 号（``BV[0-9A-Za-z]{10}``）。

    Args:
        payload: yt-dlp 元数据字典。

    Returns:
        BV 号字符串（如 ``"BV1xx411c7mD"``）。

    Raises:
        ValueError: 所有候选字段均未找到 BV 号。
    """
    candidates = [payload.get("id"), payload.get("display_id"), payload.get("webpage_url"), payload.get("url")]
    for value in candidates:
        bvid = _extract_bvid_from_text(str(value or ""))
        if bvid:
            return bvid
    raise ValueError("yt-dlp 元数据中缺少 Bilibili BV 号。")


def _extract_bvid_from_entries(payload: dict[str, object]) -> str:
    """遍历 yt-dlp 的 entries 列表，尝试从第一项中提取 BV 号。

    Args:
        payload: yt-dlp 元数据。

    Returns:
        提取到的 BV 号；全部失败则返回空字符串。
    """
    entries = payload.get("entries")
    if not isinstance(entries, list):
        return ""
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            return _extract_bvid(entry)
        except ValueError:
            continue
    return ""


def _extract_bvid_from_text(value: str) -> str:
    """用正则从任意文本中提取 Bilibili BV 号（``BV[0-9A-Za-z]{10}``）。

    Args:
        value: 任意文本（URL、字符串等）。

    Returns:
        BV 号字符串；未匹配则返回空字符串。
    """
    match = re.search(r"(BV[a-zA-Z0-9]{10})", value)
    return match.group(1) if match else ""


def _extract_page(payload: dict[str, object]) -> int:
    """从 yt-dlp 元数据中提取分 P 页码。

    依次查找 ``page_number``、``playlist_index`` 字段，
    再回退到 URL 中正则匹配 ``?p=N`` 参数。

    Args:
        payload: yt-dlp 元数据。

    Returns:
        页码（最小为 1）。
    """
    for key in ("page_number", "playlist_index"):
        value = payload.get(key)
        if isinstance(value, int) and value > 0:
            return value
    for key in ("webpage_url", "url"):
        page = _extract_page_from_text(_as_text(payload.get(key)))
        if page > 0:
            return page
    return 1


def _extract_page_from_text(value: str) -> int:
    """从 URL 或文本中正则提取 ``?p=N`` / ``&p=N`` 的分 P 页码。

    Args:
        value: 任意文本。

    Returns:
        页码；未匹配则返回 0。
    """
    match = re.search(r"(?:[?&]p=)(\d+)", value)
    if match is None:
        return 0
    return int(match.group(1))


def _as_positive_int(value: object, fallback: int) -> int:
    """安全地将值转为正整数，bool 和 <=0 的值返回 ``fallback``。

    Args:
        value: 待转换的值。
        fallback: 转换失败或值 <=0 时的默认值。

    Returns:
        正整数或 fallback。
    """
    if isinstance(value, bool):
        return fallback
    if isinstance(value, (int, float)) and value > 0:
        return int(value)
    return fallback


def _is_bvid_title(value: str) -> bool:
    """判断一个字符串是否恰好是 Bilibili BV 号（或 BV 号 + ``_pN`` 后缀）。

    Args:
        value: 待判断的字符串。

    Returns:
        是 BV 号则返回 ``True``。
    """
    return bool(re.fullmatch(r"BV[a-zA-Z0-9]{10}(?:_p\d+)?", value.strip()))


def _safe_series_key(value: str) -> str:
    """将任意字符串转为合法的系列键（仅保留字母数字、连字符和下划线）。

    Args:
        value: 原始字符串。

    Returns:
        清理后的键；完全为空时返回 ``"linked-series"``。
    """
    normalized = re.sub(r"[^a-zA-Z0-9_-]+", "-", value).strip("-")
    return normalized or "linked-series"


def _as_text(value: object) -> str:
    """安全地将值转为字符串，非 str 返回空字符串。

    Args:
        value: 待转换的值。

    Returns:
        str 则去空白后返回，其它类型返回 ``""``。
    """
    return value.strip() if isinstance(value, str) else ""


def _as_int(value: object) -> int:
    """安全地将值转为非负整数，bool 和负数均返回 0。

    Args:
        value: 待转换的值。

    Returns:
        非负整数值。
    """
    if isinstance(value, bool):
        return 0
    if isinstance(value, (int, float)):
        return max(0, int(value))
    return 0
