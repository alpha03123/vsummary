"""章节时间严重错乱时的分段编号对齐 fallback。

当 LLM 生成的总结正文完整但章节起止时间出现严重倒序/错位且常规重试仍失败时，
保留已有章节正文（标题、摘要、要点），将转写压缩为带连续整数编号 `[#1]..[#N]`
的时间块，只让 LLM 为各章节选择起始块编号，再由代码查表还原为严格单调不重叠的
秒级时间区间。
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Any

from pydantic import BaseModel, Field, ValidationError

from backend.shared.llm.json_mode import extract_json_document
from backend.video_summary.domain.models import Transcript, VideoAsset
from backend.video_summary.generation.schemas import SummaryPayload

_CHAPTER_TIME_FIELD_NAMES = frozenset({"start_seconds", "end_seconds", "image_timestamp_seconds"})
_CHAPTER_TIME_ERROR_SNIPPETS = (
    "章节必须按时间排序且互不重叠",
    "章节 start_seconds 不能小于 0",
    "章节 end_seconds 必须严格大于 start_seconds",
    "章节 image_timestamp_seconds 必须位于章节时间范围内",
)


@dataclass(frozen=True)
class TranscriptTimelineBlock:
    """供 fallback 提示词引用的转写时间块。"""

    index: int
    start_seconds: float
    end_seconds: float
    preview_text: str


class ChapterBlockAnchorPayload(BaseModel):
    """单个章节在分段编号时间轴上的起始块锚点。"""

    id: str = Field(min_length=1)
    start_block: int = Field(ge=1)


class ChapterTimelineAlignmentPayload(BaseModel):
    """章节分段编号对齐调用的结构化响应。"""

    chapters: list[ChapterBlockAnchorPayload] = Field(min_length=1)


def is_chapter_time_validation_error(error: Exception | None) -> bool:
    """判断校验异常是否完全由章节时间字段或时间顺序引起。"""
    if not isinstance(error, ValidationError):
        return False
    issues = error.errors(include_input=False, include_url=False)
    if not issues:
        return False
    return all(_is_chapter_time_issue(issue) for issue in issues)


def _is_chapter_time_issue(issue: dict[str, Any]) -> bool:
    loc = tuple(issue.get("loc") or ())
    if loc and loc[-1] in _CHAPTER_TIME_FIELD_NAMES:
        return True
    message = str(issue.get("msg") or "")
    return any(snippet in message for snippet in _CHAPTER_TIME_ERROR_SNIPPETS)


def extract_realignable_summary_payload(raw_text: str) -> dict[str, Any] | None:
    """从失败的 LLM 原始输出中提取正文完整、仅需重排章节时间的字典。"""
    try:
        parsed = extract_json_document(raw_text, require_object=True)
    except ValueError:
        return None
    if not isinstance(parsed, dict):
        return None
    title = parsed.get("title")
    chapters = parsed.get("chapters")
    if not isinstance(title, str) or not title.strip():
        return None
    if not isinstance(chapters, list) or not chapters:
        return None
    seen_ids: set[str] = set()
    copied_chapters: list[dict[str, Any]] = []
    for chapter in chapters:
        if not isinstance(chapter, dict):
            return None
        chapter_id = chapter.get("id")
        chapter_title = chapter.get("title")
        if not isinstance(chapter_id, str) or not chapter_id.strip() or chapter_id in seen_ids:
            return None
        if not isinstance(chapter_title, str) or not chapter_title.strip():
            return None
        if "key_points" in chapter and not isinstance(chapter["key_points"], list):
            return None
        seen_ids.add(chapter_id)
        copied_chapters.append(dict(chapter))
    if "key_takeaways" in parsed and not isinstance(parsed["key_takeaways"], list):
        return None
    return {**parsed, "chapters": copied_chapters}


def build_transcript_timeline_blocks(
    transcript: Transcript,
    *,
    video_duration_seconds: float | None = None,
    target_blocks: int = 80,
    max_blocks: int = 120,
    max_preview_chars: int = 120,
) -> list[TranscriptTimelineBlock]:
    """将转写段落聚合为带连续整数编号 `[#1]..[#N]` 的时间块。"""
    segments = [segment for segment in transcript.segments if segment.text.strip()]
    if not segments:
        return []

    if len(segments) <= target_blocks:
        groups = [[segment] for segment in segments]
    else:
        first_start = max(0.0, float(segments[0].start_seconds))
        last_end = max(
            float(video_duration_seconds) if video_duration_seconds is not None else 0.0,
            float(segments[-1].end_seconds),
        )
        total_span = max(1.0, last_end - first_start)
        block_duration = max(30.0, total_span / max(1, target_blocks))
        groups = []
        current_group = [segments[0]]
        group_start = max(0.0, float(segments[0].start_seconds))
        for segment in segments[1:]:
            seg_start = max(0.0, float(segment.start_seconds))
            if seg_start - group_start >= block_duration and len(groups) + 1 < max_blocks:
                groups.append(current_group)
                current_group = [segment]
                group_start = seg_start
            else:
                current_group.append(segment)
        groups.append(current_group)

    blocks: list[TranscriptTimelineBlock] = []
    previous_start = 0.0
    for idx, group in enumerate(groups, start=1):
        start_seconds = max(previous_start, max(0.0, float(group[0].start_seconds)))
        end_seconds = max(start_seconds, float(group[-1].end_seconds))
        previous_start = start_seconds
        combined = " ".join(" ".join(seg.text.split()) for seg in group if seg.text.strip())
        if len(combined) > max_preview_chars:
            combined = combined[: max_preview_chars - 1].rstrip() + "…"
        blocks.append(
            TranscriptTimelineBlock(
                index=idx,
                start_seconds=start_seconds,
                end_seconds=end_seconds,
                preview_text=combined,
            )
        )
    return blocks


def build_chapter_timeline_alignment_prompt(
    video: VideoAsset,
    raw_summary: dict[str, Any],
    blocks: list[TranscriptTimelineBlock],
) -> str:
    """构造仅请求章节起始分段编号的轻量对齐提示词。"""
    chapter_lines: list[str] = []
    for chapter in raw_summary["chapters"]:
        summary_text = " ".join(str(chapter.get("summary") or "").split())
        if len(summary_text) > 100:
            summary_text = summary_text[:99].rstrip() + "…"
        line = f'- {chapter["id"]}｜{chapter["title"]}'
        if summary_text:
            line += f"：{summary_text}"
        chapter_lines.append(line)

    block_lines = [f"[#{block.index}] {block.preview_text}" for block in blocks]
    max_block = len(blocks)
    return (
        "下面是一份已经写好的视频章节大纲，以及按时间先后编号的视频转写片段。\n"
        f"视频标题：{video.title}\n\n"
        "任务：请为每个章节选出它开始讲的片段编号 `start_block`（1 到 "
        f"{max_block} 之间的整数）。\n"
        "要求：\n"
        "1. 只输出 JSON，不要输出任何额外解释。\n"
        "2. 保留全部章节的 `id` 与先后顺序，不要增删章节。\n"
        "3. `start_block` 必须按章节顺序严格递增（第一章通常从 1 开始）。\n"
        "4. 不要输出秒数，只输出片段整数编号。\n\n"
        "JSON 结构：\n"
        "{\n"
        '  "chapters": [\n'
        '    {"id": "chapter-1", "start_block": 1}\n'
        "  ]\n"
        "}\n\n"
        "已有章节：\n"
        + "\n".join(chapter_lines)
        + "\n\n按时间顺序编号的转写片段：\n"
        + "\n".join(block_lines)
    )


def apply_chapter_block_alignment(
    raw_summary: dict[str, Any],
    alignment: ChapterTimelineAlignmentPayload,
    blocks: list[TranscriptTimelineBlock],
    *,
    video_duration_seconds: float | None,
) -> SummaryPayload:
    """将模型返回的分段编号查表还原为严格单调不重叠的章节时间区间。"""
    if not blocks:
        raise ValueError("转写时间块为空，无法执行章节时间对齐。")

    chapters = [dict(chapter) for chapter in raw_summary["chapters"]]
    timeline_start = max(0.0, blocks[0].start_seconds)
    timeline_end = max(
        float(video_duration_seconds) if video_duration_seconds is not None else 0.0,
        blocks[-1].end_seconds,
    )
    if timeline_end <= timeline_start:
        raise ValueError("视频有效时长不足，无法执行章节时间对齐。")

    start_blocks = _match_chapter_start_blocks(chapters, alignment.chapters, block_count=len(blocks))
    raw_starts = [blocks[block_index - 1].start_seconds for block_index in start_blocks]
    starts = _resolve_strict_chapter_starts(raw_starts, timeline_start=timeline_start, timeline_end=timeline_end)

    for index, chapter in enumerate(chapters):
        chapter_start = starts[index]
        chapter_end = starts[index + 1] if index + 1 < len(chapters) else timeline_end
        chapter["start_seconds"] = chapter_start
        chapter["end_seconds"] = chapter_end
        chapter["image_timestamp_seconds"] = _reconcile_image_timestamp(
            chapter.get("image_timestamp_seconds"),
            start_seconds=chapter_start,
            end_seconds=chapter_end,
        )

    return SummaryPayload.model_validate({**raw_summary, "chapters": chapters})


def _match_chapter_start_blocks(
    chapters: list[dict[str, Any]],
    anchors: list[ChapterBlockAnchorPayload],
    *,
    block_count: int,
) -> list[int]:
    anchor_by_id = {anchor.id: anchor.start_block for anchor in anchors}
    chapter_count = len(chapters)
    resolved: list[int] = []
    for index, chapter in enumerate(chapters):
        chapter_id = str(chapter["id"])
        if chapter_id in anchor_by_id:
            raw_block = anchor_by_id[chapter_id]
        elif len(anchors) == chapter_count:
            raw_block = anchors[index].start_block
        else:
            raw_block = 1 + int(index * block_count / max(1, chapter_count))
        resolved.append(min(max(1, int(raw_block)), block_count))
    return resolved


def _resolve_strict_chapter_starts(
    raw_starts: list[float],
    *,
    timeline_start: float,
    timeline_end: float,
) -> list[float]:
    count = len(raw_starts)
    if count == 1:
        single = min(max(raw_starts[0], timeline_start), timeline_end)
        return [timeline_start if single >= timeline_end else single]

    mono: list[float] = []
    for value in raw_starts:
        clamped = min(max(float(value), timeline_start), timeline_end)
        if mono:
            clamped = max(clamped, mono[-1])
        mono.append(clamped)

    if mono[0] >= timeline_end:
        step = (timeline_end - timeline_start) / count
        return _round_if_strict([timeline_start + step * i for i in range(count)], timeline_end)

    # 先把撞上 timeline_end 的尾部章节拉回最后一个 < timeline_end 的锚点之后均匀展开。
    if mono[-1] >= timeline_end:
        tail = next(i for i, val in enumerate(mono) if val >= timeline_end)
        anchor = tail - 1
        span = timeline_end - mono[anchor]
        segment_count = count - anchor
        for offset in range(1, segment_count):
            mono[anchor + offset] = mono[anchor] + span * offset / segment_count

    # 再将所有重复/持平的区间在其与下一更大锚点之间均匀展开，保证严格递增。
    starts = list(mono)
    index = 0
    while index < count:
        end_run = index
        while end_run + 1 < count and starts[end_run + 1] <= starts[index]:
            end_run += 1
        if end_run > index:
            upper = starts[end_run + 1] if end_run + 1 < count else timeline_end
            run_len = end_run - index + 1
            base = starts[index]
            span = upper - base
            for offset in range(1, run_len):
                starts[index + offset] = base + span * offset / run_len
        index = end_run + 1

    return _round_if_strict(starts, timeline_end)


def _round_if_strict(starts: list[float], timeline_end: float) -> list[float]:
    rounded = [round(value, 1) for value in starts]
    if rounded[-1] < timeline_end and all(rounded[i] < rounded[i + 1] for i in range(len(rounded) - 1)):
        return rounded
    return starts


def _reconcile_image_timestamp(
    raw_value: Any,
    *,
    start_seconds: float,
    end_seconds: float,
) -> float | None:
    if raw_value is None:
        return None
    if not isinstance(raw_value, bool):
        try:
            numeric = float(raw_value)
        except (TypeError, ValueError):
            numeric = None
        if numeric is not None and math.isfinite(numeric) and start_seconds <= numeric <= end_seconds:
            return numeric
    midpoint = round((start_seconds + end_seconds) / 2.0, 1)
    if start_seconds <= midpoint <= end_seconds:
        return midpoint
    return (start_seconds + end_seconds) / 2.0
