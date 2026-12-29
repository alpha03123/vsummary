"""导图和知识卡片使用同一份结构化概况作为请求前缀。"""

import json

from backend.video_summary.domain.models import TranscriptSegment
from backend.video_summary.generation.prompts.summary import segments_to_text, transcript_context

_CHAPTER_METADATA = frozenset({"image_filename", "image_timestamp_seconds", "image_url", "transcript_segments"})


def summary_context(title: str, summary_data: dict[str, object], *, excerpt: str = "") -> str:
    """还原 SQL 章节内的转写，复用概况和笔记阶段的前缀，不重复发送原文。"""
    cleaned = dict(summary_data)
    chapters = cleaned.get("chapters")
    segments = []
    if isinstance(chapters, list):
        outline = []
        for chapter in chapters:
            if not isinstance(chapter, dict):
                outline.append(chapter)
                continue
            segments.extend(TranscriptSegment(**row) for row in chapter.get("transcript_segments", []))
            outline.append({k: v for k, v in chapter.items() if k not in _CHAPTER_METADATA})
        cleaned["chapters"] = outline
    prefix = transcript_context(title, segments_to_text(segments)) if segments else f"视频标题：{title}\n"
    data = json.dumps(cleaned, ensure_ascii=False, indent=2)
    context = f"{prefix}结构化概况 JSON：\n{data}\n"
    if excerpt and not "\n".join(s.text for s in segments).startswith(excerpt):
        context += f"转写文本：{excerpt}\n"
    return context
