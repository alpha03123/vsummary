"""共享视频帧池：均匀采样、相邻去重并拼成九宫格视觉输入。"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from collections.abc import Callable
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
from threading import BoundedSemaphore, Lock

from PIL import Image, ImageChops, ImageDraw, ImageStat

from backend.core.concurrency import FileRequestLimiter, request_slot
from backend.shared.filesystem import atomic_write_text
from backend.video_summary.generation.cancellation import GenerationCancellationContext, ProcessHandle
from backend.video_summary.generation.ports import NoVideoFramesError
from backend.video_summary.generation.stage_cache import video_fingerprint
from backend.video_summary.infrastructure.media_tools import FfmpegMediaProcessor, _cached_has_video_stream


LOGGER = logging.getLogger(__name__)
_PTS_TIME_PATTERN = re.compile(r"pts_time:([0-9]+(?:\.[0-9]+)?)")
_SHORT_VIDEO_UNIFORM_STREAM_MAX_SECONDS = 300.0
_STREAM_SCALE_FILTER = "scale=320:180:force_original_aspect_ratio=decrease"
GRID_COLUMNS = 3
GRID_ROWS = 3
TILES_PER_GRID = GRID_COLUMNS * GRID_ROWS
TILE_SIZE = (320, 180)
_POOL_LOCKS: dict[Path, Lock] = {}
_POOL_LOCKS_GUARD = Lock()
# Sampling a pool runs dozens of ffmpeg decodes back to back. Small servers set
# VSUMMARY_FRAME_EXTRACTION_CONCURRENCY (Cloud uses 1) so videos take turns instead of saturating the
# CPU together; unset means no limit. Cached pools never wait.
_EXTRACTION_LIMIT = os.environ.get("VSUMMARY_FRAME_EXTRACTION_CONCURRENCY", "").strip()
_EXTRACTION_SLOTS = BoundedSemaphore(max(1, int(_EXTRACTION_LIMIT))) if _EXTRACTION_LIMIT else nullcontext()


_shared_slots: FileRequestLimiter | None = None


def configure_frame_slots(root: Path) -> None:
    """Share the host's extraction budget between independent API and worker processes."""
    global _shared_slots
    _shared_slots = FileRequestLimiter(root, {"frames": max(1, int(_EXTRACTION_LIMIT or 1))})


@contextmanager
def frame_extraction_slot(*, wait: bool = True):
    if _shared_slots is None:
        with _EXTRACTION_SLOTS:
            yield
        return
    with request_slot("frames", limiter=_shared_slots, wait=wait):
        yield


@dataclass(frozen=True)
class VisualFramePool:
    """同一视频、同一预算下可复用的九宫格视觉输入。"""

    image_paths: list[Path]
    timestamps_by_image: list[list[float]]


def build_or_load_visual_frame_pool(
    *,
    video_path: Path,
    output_dir: Path,
    max_input_images: int,
    media_processor: FfmpegMediaProcessor | None = None,
    on_progress: Callable[[int, int], None] | None = None,
    cancellation: GenerationCancellationContext | None = None,
) -> VisualFramePool:
    """构建或复用按视频时间均匀覆盖的九宫格帧池。"""
    if max_input_images <= 0:
        raise ValueError("max_input_images 必须是正整数。")
    processor = media_processor or FfmpegMediaProcessor()
    pool_dir = output_dir / "visual_frame_pool" / f"grid-{max_input_images}"
    lock = _pool_lock(pool_dir)
    with lock:
        return _build_or_load_visual_frame_pool(
            video_path=video_path,
            pool_dir=pool_dir,
            max_input_images=max_input_images,
            processor=processor,
            on_progress=on_progress,
            cancellation=cancellation,
        )


def _build_or_load_visual_frame_pool(
    *,
    video_path: Path,
    pool_dir: Path,
    max_input_images: int,
    processor: FfmpegMediaProcessor,
    on_progress: Callable[[int, int], None] | None = None,
    cancellation: GenerationCancellationContext | None = None,
) -> VisualFramePool:
    manifest_path = pool_dir / "manifest.json"
    raw_dir = pool_dir / "raw"
    fingerprint = video_fingerprint(video_path)
    cached = _load_pool(manifest_path, pool_dir, fingerprint)
    if cached is not None:
        _remove_raw_frames(raw_dir)
        return cached

    with frame_extraction_slot():
        return _sample_visual_frame_pool(
            video_path=video_path,
            pool_dir=pool_dir,
            max_input_images=max_input_images,
            processor=processor,
            fingerprint=fingerprint,
            on_progress=on_progress,
            cancellation=cancellation,
        )


def _sample_visual_frame_pool(
    *,
    video_path: Path,
    pool_dir: Path,
    max_input_images: int,
    processor: FfmpegMediaProcessor,
    fingerprint: str,
    on_progress: Callable[[int, int], None] | None,
    cancellation: GenerationCancellationContext | None = None,
) -> VisualFramePool:
    manifest_path = pool_dir / "manifest.json"
    raw_dir = pool_dir / "raw"
    try:
        duration = processor.probe_duration(video_path)
        timestamps = _candidate_timestamps(duration, max_input_images * TILES_PER_GRID)
        target_count = len(timestamps)
        raw_frames: list[tuple[float, Path]] | None = None

        if type(processor) is FfmpegMediaProcessor and duration >= 5.0 and target_count >= 4:
            if not _cached_has_video_stream(video_path):
                return VisualFramePool(image_paths=[], timestamps_by_image=[])
            raw_frames = _sample_via_streaming_ffmpeg(
                video_path=video_path,
                duration=duration,
                target_count=target_count,
                raw_dir=raw_dir,
                cancellation=cancellation,
                on_progress=on_progress,
            )

        if raw_frames is None:
            raw_frames = _sample_via_per_frame_seek(
                video_path=video_path,
                timestamps=timestamps,
                raw_dir=raw_dir,
                processor=processor,
                cancellation=cancellation,
                on_progress=on_progress,
            )
            if raw_frames is None:
                return VisualFramePool(image_paths=[], timestamps_by_image=[])

        grid_dir = pool_dir / "grids"
        image_paths: list[Path] = []
        timestamps_by_image: list[list[float]] = []
        for index in range(0, len(raw_frames), TILES_PER_GRID):
            group = raw_frames[index:index + TILES_PER_GRID]
            grid_path = grid_dir / f"grid-{index // TILES_PER_GRID + 1:02d}.jpg"
            _compose_grid(group, grid_path)
            image_paths.append(grid_path)
            timestamps_by_image.append([timestamp for timestamp, _ in group])

        pool_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_text(
            manifest_path,
            json.dumps(
                {
                    "max_input_images": max_input_images,
                    "video_fingerprint": fingerprint,
                    "images": [path.name for path in image_paths],
                    "timestamps": timestamps_by_image,
                },
                ensure_ascii=False,
                indent=2,
            ),
        )
        return VisualFramePool(image_paths=image_paths, timestamps_by_image=timestamps_by_image)
    finally:
        _remove_raw_frames(raw_dir)


def _sample_via_streaming_ffmpeg(
    *,
    video_path: Path,
    duration: float,
    target_count: int,
    raw_dir: Path,
    cancellation: GenerationCancellationContext | None,
    on_progress: Callable[[int, int], None] | None,
) -> list[tuple[float, Path]] | None:
    """单进程流式抽低分辨率缩略图：优先 `-discard nokey` 关键帧扫描，短视频稀疏时回退单遍低帧率扫描。"""
    raw_dir.mkdir(parents=True, exist_ok=True)
    keyframe_candidates = _extract_keyframe_thumbnails(
        video_path=video_path,
        duration=duration,
        target_count=target_count,
        raw_dir=raw_dir,
        cancellation=cancellation,
    )
    min_expected = max(4, min(target_count // 3, int(duration / 15.0)))
    candidates: list[tuple[float, Path]] = []
    if len(keyframe_candidates) >= min_expected:
        candidates = _subsample_candidates(keyframe_candidates, target_count)
    elif duration <= _SHORT_VIDEO_UNIFORM_STREAM_MAX_SECONDS:
        _clear_dir(raw_dir)
        uniform_candidates = _extract_uniform_thumbnails(
            video_path=video_path,
            duration=duration,
            target_count=target_count,
            raw_dir=raw_dir,
            cancellation=cancellation,
        )
        if uniform_candidates:
            candidates = _subsample_candidates(uniform_candidates, target_count)

    if not candidates:
        _clear_dir(raw_dir)
        return None

    distinct: list[tuple[float, Path]] = []
    for timestamp, path in candidates:
        if path.is_file() and _is_distinct_frame(path, distinct[-1][1] if distinct else None):
            distinct.append((timestamp, path))
    if on_progress is not None:
        on_progress(target_count, target_count)
    return distinct


def _sample_via_per_frame_seek(
    *,
    video_path: Path,
    timestamps: list[float],
    raw_dir: Path,
    processor: FfmpegMediaProcessor,
    cancellation: GenerationCancellationContext | None,
    on_progress: Callable[[int, int], None] | None,
) -> list[tuple[float, Path]] | None:
    raw_frames: list[tuple[float, Path]] = []
    total = len(timestamps)
    progress_step = max(1, total // 6)
    is_native_ffmpeg = type(processor) is FfmpegMediaProcessor
    for index, timestamp in enumerate(timestamps, start=1):
        if cancellation is not None and cancellation.cancel_requested:
            raise InterruptedError("生成已取消")
        filename = f"{timestamp:.3f}".rstrip("0").rstrip(".") + ".jpg"
        target = raw_dir / filename
        try:
            if is_native_ffmpeg and cancellation is not None:
                processor.extract_frame(video_path, timestamp, target, cancellation=cancellation)
            else:
                processor.extract_frame(video_path, timestamp, target)
        except NoVideoFramesError:
            return None
        except InterruptedError:
            raise
        except Exception:
            continue
        finally:
            if on_progress is not None and (index == 1 or index == total or index % progress_step == 0):
                on_progress(index, total)
        if target.is_file() and _is_distinct_frame(target, raw_frames[-1][1] if raw_frames else None):
            raw_frames.append((timestamp, target))
    return raw_frames


def _run_streaming_ffmpeg(
    command: list[str],
    *,
    timeout_seconds: float,
    cancellation: GenerationCancellationContext | None,
) -> tuple[int, str]:
    if cancellation is not None and cancellation.cancel_requested:
        raise InterruptedError("生成已取消")
    proc = subprocess.Popen(
        command,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    stderr_bytes = b""
    handle = ProcessHandle(_proc=proc) if cancellation is not None else None
    if handle is not None and cancellation is not None:
        cancellation.register(handle)
    try:
        try:
            _, stderr_bytes = proc.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                pass
            LOGGER.warning("streaming frame pool ffmpeg timed out after %.1fs", timeout_seconds)
            return -1, ""
    finally:
        if handle is not None and cancellation is not None:
            cancellation.unregister(handle)
    if cancellation is not None and cancellation.cancel_requested:
        raise InterruptedError("生成已取消")
    return proc.returncode, (stderr_bytes or b"").decode("utf-8", errors="replace")


def _extract_keyframe_thumbnails(
    *,
    video_path: Path,
    duration: float,
    target_count: int,
    raw_dir: Path,
    cancellation: GenerationCancellationContext | None,
) -> list[tuple[float, Path]]:
    min_gap = max(0.5, (duration / max(1, target_count)) * 0.75)
    command = [
        "ffmpeg",
        "-v",
        "info",
        "-nostdin",
        "-y",
        "-threads",
        "1",
        "-discard",
        "nokey",
        "-i",
        str(video_path),
        "-vf",
        f"select='eq(pict_type,I)*if(isnan(prev_selected_t),1,gte(t-prev_selected_t,{min_gap:.3f}))',{_STREAM_SCALE_FILTER},showinfo",
        "-vsync",
        "vfr",
        "-q:v",
        "5",
        str(raw_dir / "kf-%05d.jpg"),
    ]
    timeout_seconds = min(180.0, max(60.0, duration * 0.15))
    returncode, stderr = _run_streaming_ffmpeg(command, timeout_seconds=timeout_seconds, cancellation=cancellation)
    if returncode != 0:
        return []
    timestamps = [round(float(match), 3) for match in _PTS_TIME_PATTERN.findall(stderr)]
    files = sorted(raw_dir.glob("kf-*.jpg"))
    if not files:
        return []
    last = max(0.0, duration - 0.5)
    return [
        (timestamps[idx] if idx < len(timestamps) else round(min(last, idx * min_gap), 3), file_path)
        for idx, file_path in enumerate(files)
    ]


def _extract_uniform_thumbnails(
    *,
    video_path: Path,
    duration: float,
    target_count: int,
    raw_dir: Path,
    cancellation: GenerationCancellationContext | None,
) -> list[tuple[float, Path]]:
    last = max(0.0, duration - 1.0)
    step = max(0.5, last / max(1, target_count - 1))
    command = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-y",
        "-threads",
        "1",
        "-i",
        str(video_path),
        "-vf",
        f"fps=1/{step:.6f},{_STREAM_SCALE_FILTER}",
        "-q:v",
        "5",
        str(raw_dir / "uf-%05d.jpg"),
    ]
    timeout_seconds = min(120.0, max(45.0, duration * 0.6))
    returncode, _ = _run_streaming_ffmpeg(command, timeout_seconds=timeout_seconds, cancellation=cancellation)
    if returncode != 0:
        return []
    files = sorted(raw_dir.glob("uf-*.jpg"))
    if not files:
        return []
    return [(round(min(last, idx * step), 3), file_path) for idx, file_path in enumerate(files)]


def _subsample_candidates(candidates: list[tuple[float, Path]], target_count: int) -> list[tuple[float, Path]]:
    if len(candidates) <= target_count:
        return candidates
    if target_count == 1:
        return [candidates[0]]
    last_index = len(candidates) - 1
    chosen = [round(i * last_index / (target_count - 1)) for i in range(target_count)]
    return [candidates[idx] for idx in chosen]


def _clear_dir(directory: Path) -> None:
    if not directory.exists():
        return
    for item in directory.iterdir():
        if item.is_file():
            item.unlink(missing_ok=True)


def _pool_lock(pool_dir: Path) -> Lock:
    key = pool_dir.resolve()
    with _POOL_LOCKS_GUARD:
        lock = _POOL_LOCKS.get(key)
        if lock is None:
            lock = Lock()
            _POOL_LOCKS[key] = lock
        return lock


def _candidate_timestamps(duration: float, target_count: int) -> list[float]:
    if duration <= 0:
        return [0.0]
    count = min(target_count, max(1, math.ceil(duration)))
    if count == 1:
        return [0.0]
    # The last decodable frame sits up to a frame interval before the container duration; asking for
    # duration - 0.001 yields no frame, so the final sample stays a second inside the end.
    last = max(0.0, duration - 1.0)
    return [round(index * last / (count - 1), 3) for index in range(count)]


def _is_distinct_frame(path: Path, previous_path: Path | None) -> bool:
    if previous_path is None:
        return True
    with Image.open(path) as current, Image.open(previous_path) as previous:
        current_thumb = current.convert("L").resize((32, 18))
        previous_thumb = previous.convert("L").resize((32, 18))
        difference = ImageStat.Stat(ImageChops.difference(current_thumb, previous_thumb)).mean[0]
    return difference >= 2.0


def _compose_grid(group: list[tuple[float, Path]], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    canvas = Image.new("RGB", (TILE_SIZE[0] * GRID_COLUMNS, TILE_SIZE[1] * GRID_ROWS), "black")
    draw = ImageDraw.Draw(canvas)
    for index, (timestamp, path) in enumerate(group):
        with Image.open(path) as source:
            tile = source.convert("RGB").resize(TILE_SIZE)
        x = (index % GRID_COLUMNS) * TILE_SIZE[0]
        y = (index // GRID_COLUMNS) * TILE_SIZE[1]
        canvas.paste(tile, (x, y))
        draw.rectangle((x + 6, y + 6, x + 78, y + 27), fill="black")
        draw.text((x + 10, y + 9), _format_timestamp(timestamp), fill="white")
    canvas.save(output_path, format="JPEG", quality=85)


def _load_pool(manifest_path: Path, pool_dir: Path, fingerprint: str) -> VisualFramePool | None:
    if not manifest_path.is_file():
        return None
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
        if payload.get("video_fingerprint") != fingerprint:
            return None
        names = payload.get("images")
        timestamps = payload.get("timestamps")
        if not isinstance(names, list) or not isinstance(timestamps, list) or len(names) != len(timestamps):
            return None
        paths = [pool_dir / "grids" / str(name) for name in names]
        if not all(path.is_file() for path in paths):
            return None
        normalized_timestamps = [[float(value) for value in group] for group in timestamps if isinstance(group, list)]
        if len(normalized_timestamps) != len(paths):
            return None
        return VisualFramePool(image_paths=paths, timestamps_by_image=normalized_timestamps)
    except (OSError, ValueError, TypeError):
        return None


def _remove_raw_frames(raw_dir: Path) -> None:
    if raw_dir.exists():
        shutil.rmtree(raw_dir)


def _format_timestamp(seconds: float) -> str:
    whole = max(0, int(seconds))
    minutes, second_part = divmod(whole, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02d}:{minutes:02d}:{second_part:02d}" if hours else f"{minutes:02d}:{second_part:02d}"
