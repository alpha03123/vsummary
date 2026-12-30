"""视频库制品的 Markdown 渲染器。

把转写稿、知识卡、笔记、混合总览等制品 dict 序列化为可直接下载/分享的
Markdown 文本；同时附带强类型校验，缺字段时抛出 `ValueError`。
"""

from __future__ import annotations

from typing import Any
import re

from backend.video_summary.library.note_images import readable_note_content
from backend.video_summary.generation.prompts import format_timestamp


# Export headings follow the language of the exported content itself, so an artifact generated in
# English gets English headings and older Chinese artifacts keep Chinese ones.
_LABELS: dict[str, dict[str, str]] = {
    "zh": {
        "transcript_title": "转写稿", "language": "语言", "duration": "时长", "transcript_section": "原文转写",
        "cards_title": "知识卡片", "kind": "类型", "tags": "标签", "keywords": "关键词",
        "summary": "摘要", "details": "详情", "list_sep": "、",
        "plan_title": "学习计划", "prerequisites": "前置知识", "goal": "目标：", "watch": "要看的内容：",
        "focus": "重点：", "practice": "练习：",
        "notes_title": "笔记", "source": "来源", "created_at": "创建时间", "updated_at": "更新时间",
        "core_problem": "核心问题", "key_takeaways": "关键收获", "chapters": "章节纪要",
        "show_chapter_transcript": "查看本章原文",
    },
    "en": {
        "transcript_title": "Transcript", "language": "Language", "duration": "Duration", "transcript_section": "Transcript",
        "cards_title": "Knowledge Cards", "kind": "Type", "tags": "Tags", "keywords": "Keywords",
        "summary": "Summary", "details": "Details", "list_sep": ", ",
        "plan_title": "Study Plan", "prerequisites": "Prerequisites", "goal": "Goal: ", "watch": "Watch:",
        "focus": "Focus:", "practice": "Practice:",
        "notes_title": "Notes", "source": "Source", "created_at": "Created", "updated_at": "Updated",
        "core_problem": "Core Problem", "key_takeaways": "Key Takeaways", "chapters": "Chapters",
        "show_chapter_transcript": "Show transcript for this chapter",
    },
}
_TRANSCRIPT_TITLE_PATTERN = re.compile(r"# .+ (转写稿|Transcript)")
_TRANSCRIPT_SECTIONS = ("## 原文转写", "## Transcript")
_CJK = re.compile(r"[\u3400-\u9fff\uf900-\ufaff]")
_LATIN = re.compile(r"[A-Za-z]")


def _content_language(*texts: object) -> str:
    """`en` when the content is mostly Latin script, otherwise `zh` (the historical default)."""
    joined = " ".join(_flatten_text(value) for value in texts)
    cjk = len(_CJK.findall(joined))
    latin = len(_LATIN.findall(joined))
    # One Chinese character carries about as much as a short English word (~4 letters).
    return "en" if latin > 0 and cjk * 4 < latin else "zh"


def _flatten_text(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return " ".join(_flatten_text(item) for item in value.values())
    if isinstance(value, list | tuple):
        return " ".join(_flatten_text(item) for item in value)
    return ""


def _edit_timestamp(seconds: float) -> str:
    whole, milliseconds = divmod(round(seconds * 1000), 1000)
    stamp = format_timestamp(whole)
    return f"{stamp}.{milliseconds:03d}" if milliseconds else stamp


def render_transcript_markdown(payload: dict[str, Any]) -> str:
    """把转写制品渲染为带时间戳小节的 Markdown。

    Args:
        payload: 包含 `title`、`language`（可选）、`duration_seconds`（可选）、
            `segments` 的字典，每个 segment 至少含 `start_seconds`/`end_seconds`/`text`。

    Returns:
        以 `\\n` 结尾的 Markdown 字符串。

    Raises:
        ValueError: 必填字段缺失或类型不匹配时抛出，错误信息含字段路径。
    """
    title = _require_text(payload.get("title"), "title")
    segments = _require_list(payload.get("segments"), "segments")

    labels = _LABELS[_content_language([item.get("text") for item in segments if isinstance(item, dict)])]
    colon = "：" if labels is _LABELS["zh"] else ": "
    lines = [f"# {title} {labels['transcript_title']}", ""]
    language = payload.get("language")
    if isinstance(language, str) and language.strip():
        lines.append(f"- {labels['language']}{colon}{language.strip()}")
    duration = payload.get("duration_seconds")
    if isinstance(duration, int | float):
        lines.append(f"- {labels['duration']}{colon}{format_timestamp(float(duration))}")
    if len(lines) > 2:
        lines.append("")

    lines.append(f"## {labels['transcript_section']}")
    lines.append("")
    for index, item in enumerate(segments):
        if not isinstance(item, dict):
            raise ValueError(f"segments[{index}] 必须是对象。")
        start = _require_number(item.get("start_seconds"), f"segments[{index}].start_seconds")
        end = _require_number(item.get("end_seconds"), f"segments[{index}].end_seconds")
        text = _require_text(item.get("text"), f"segments[{index}].text")
        lines.append(f"### {_edit_timestamp(start)} - {_edit_timestamp(end)}")
        lines.append(text)
        lines.append("")

    return "\n".join(lines).strip() + "\n"


def parse_transcript_markdown(markdown: str) -> list[dict[str, object]]:
    """严格解析 ``render_transcript_markdown`` 生成的转写 Markdown。"""
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not lines or not _TRANSCRIPT_TITLE_PATTERN.fullmatch(lines[0]):
        raise ValueError("第 1 行必须是 '# 视频标题 转写稿'。")
    section = next((line for line in _TRANSCRIPT_SECTIONS if line in lines), None)
    if section is None:
        raise ValueError("缺少 '## 原文转写' 标题。")
    start = lines.index(section) + 1
    header = re.compile(r"^### (?P<start>\d{2}:\d{2}(?::\d{2})?(?:\.\d{1,3})?) - (?P<end>\d{2}:\d{2}(?::\d{2})?(?:\.\d{1,3})?)$")
    segments: list[dict[str, object]] = []
    index = start
    while index < len(lines):
        if not lines[index].strip():
            index += 1
            continue
        match = header.fullmatch(lines[index])
        if match is None:
            raise ValueError(f"原文转写第 {index + 1} 行必须是 '### 00:00 - 00:00'。")
        index += 1
        text_lines: list[str] = []
        while index < len(lines) and not lines[index].startswith("### "):
            text_lines.append(lines[index])
            index += 1
        while text_lines and not text_lines[0].strip():
            text_lines.pop(0)
        while text_lines and not text_lines[-1].strip():
            text_lines.pop()
        text = "\n".join(text_lines).strip()
        if not text:
            raise ValueError(f"时间段 {match.group('start')} - {match.group('end')} 的转写不能为空。")
        begin = _parse_timestamp(match.group("start"))
        end = _parse_timestamp(match.group("end"))
        if end < begin:
            raise ValueError("转写结束时间不能早于开始时间。")
        segments.append({"start_seconds": begin, "end_seconds": end, "text": text})
    if not segments:
        raise ValueError("转写至少需要一个有效时间段。")
    return segments


def _parse_timestamp(value: str) -> float:
    parts = [float(part) for part in value.split(":")]
    if len(parts) == 2:
        return float(parts[0] * 60 + parts[1])
    return float(parts[0] * 3600 + parts[1] * 60 + parts[2])


def render_knowledge_cards_markdown(payload: dict[str, Any]) -> str:
    """把知识卡集合渲染为 Markdown。

    Args:
        payload: 包含 `title` 与 `cards` 列表的字典；每张卡需要
            `title`/`kind`/`summary`/`details`/`tags`/`keywords` 字段。

    Returns:
        以 `\\n` 结尾的 Markdown 字符串，每张卡作为独立的 `##` 段落。

    Raises:
        ValueError: 必填字段缺失或类型不匹配时抛出。
    """
    title = _require_text(payload.get("title"), "title")
    cards = _require_list(payload.get("cards"), "cards")

    labels = _LABELS[_content_language([
        [item.get("title"), item.get("summary"), item.get("details")] for item in cards if isinstance(item, dict)
    ])]
    lines = [f"# {title} {labels['cards_title']}", ""]
    for index, item in enumerate(cards):
        if not isinstance(item, dict):
            raise ValueError(f"cards[{index}] 必须是对象。")
        lines.extend(_render_knowledge_card(item, index, labels))

    return "\n".join(lines).strip() + "\n"


def render_study_plan_markdown(plan: dict[str, Any]) -> str:
    """学习计划：每天一节，列出要看的片段（带时间点）、目标、重点和练习。"""
    sessions = plan.get("sessions") or []
    language = _content_language(plan.get("overview"), [
        [session.get("title"), session.get("goal"), session.get("focus"), session.get("practice")] for session in sessions
    ])
    labels = _LABELS[language]
    total = int(plan.get("total_minutes") or 0)
    daily = plan.get("daily_minutes", 0)
    if language == "en":
        total_text = f"{total} min" if total < 60 else (f"{total // 60} h {total % 60} min" if total % 60 else f"{total // 60} h")
        stats = f"{len(sessions)} days · about {daily} min a day · " + (
            f"{plan['video_minutes']} min of video" if plan.get("video_minutes") else f"about {total_text} in total")
    else:
        total_text = f"{total} 分钟" if total < 60 else (f"{total // 60} 小时 {total % 60} 分" if total % 60 else f"{total // 60} 小时")
        stats = f"共 {len(sessions)} 天 · 每天约 {daily} 分钟 · " + (
            f"视频共 {plan['video_minutes']} 分钟" if plan.get("video_minutes") else f"合计约 {total_text}")
    lines = [f"# {plan.get('title', '')} {labels['plan_title']}", "", stats, ""]
    if plan.get("overview"):
        lines += [str(plan["overview"]), ""]
    if plan.get("prerequisites"):
        lines += [f"## {labels['prerequisites']}", "", *[f"- {item}" for item in plan["prerequisites"]], ""]
    series = plan.get("kind") == "series"
    for session in sessions:
        if language == "en":
            heading = f"## Day {session['index']}: {session.get('title', '')} (about {session.get('study_minutes', 0)} min)"
        else:
            heading = f"## 第 {session['index']} 天：{session.get('title', '')}（约 {session.get('study_minutes', 0)} 分钟）"
        lines += [heading, ""]
        if session.get("goal"):
            lines += [f"{labels['goal']}{session['goal']}", ""]
        lines.append(labels["watch"])
        for segment in session.get("segments") or []:
            span = f"{format_timestamp(segment['start_seconds'])}–{format_timestamp(segment['end_seconds'])}"
            prefix = f"{segment.get('video_title', '')} · " if series else ""
            lines.append(f"- {prefix}{segment.get('chapter_title', '')}" + (f" ({span})" if language == "en" else f"（{span}）"))
        lines.append("")
        if session.get("focus"):
            lines += [labels["focus"], *[f"- {item}" for item in session["focus"]], ""]
        if session.get("practice"):
            lines += [labels["practice"], *[f"- {item}" for item in session["practice"]], ""]
    return "\n".join(lines).rstrip() + "\n"


def render_notes_markdown(title: str, payload: dict[str, Any]) -> str:
    """把笔记集合渲染为 Markdown。

    Args:
        title: 笔记所属视频标题，直接用作 H1。
        payload: 包含 `notes` 列表的字典；每条笔记需要
            `title`/`content`/`source`/`created_at`/`updated_at`。

    Returns:
        以 `\\n` 结尾的 Markdown 字符串，每条笔记作为独立的 `##` 段落。

    Raises:
        ValueError: 必填字段缺失或类型不匹配时抛出。
    """
    notes = _require_list(payload.get("notes"), "notes")
    labels = _LABELS[_content_language([
        [item.get("title"), item.get("content")] for item in notes if isinstance(item, dict)
    ])]
    lines = [f"# {_require_text(title, 'title')} {labels['notes_title']}", ""]
    for index, item in enumerate(notes):
        if not isinstance(item, dict):
            raise ValueError(f"notes[{index}] 必须是对象。")
        lines.extend(_render_note(item, index, labels))
    return "\n".join(lines).strip() + "\n"


def render_mixed_overview_markdown(summary_payload: dict[str, Any], transcript_payload: dict[str, Any]) -> str:
    """把总结 + 转写合并渲染为「章节纪要」Markdown。

    用于在工作区导出「总览 + 章节要点 + 章节对应原文」合并稿。
    每个章节会附带一个 `<details>` 折叠区，列出该章节时间区间内的转写片段。

    Args:
        summary_payload: 总结制品 dict，含 `title`/`core_problem`（可选）/
            `key_takeaways`（可选）/`chapters` 列表。
        transcript_payload: 转写制品 dict，含 `segments` 列表。

    Returns:
        以 `\\n` 结尾的 Markdown 字符串。

    Raises:
        ValueError: 必填字段缺失或类型不匹配时抛出。
    """
    title = _require_text(summary_payload.get("title"), "title")
    chapters = _require_list(summary_payload.get("chapters"), "chapters")
    transcript_segments = _require_list(transcript_payload.get("segments"), "segments")

    language = _content_language(
        summary_payload.get("core_problem"), summary_payload.get("key_takeaways"),
        [[chapter.get("title"), chapter.get("summary")] for chapter in chapters if isinstance(chapter, dict)],
    )
    labels = _LABELS[language]
    lines = [f"# {title}", ""]
    core_problem = summary_payload.get("core_problem")
    if isinstance(core_problem, str) and core_problem.strip():
        lines.extend([f"## {labels['core_problem']}", "", core_problem.strip(), ""])

    key_takeaways = summary_payload.get("key_takeaways")
    if isinstance(key_takeaways, list) and key_takeaways:
        lines.extend([f"## {labels['key_takeaways']}", ""])
        for index, takeaway in enumerate(key_takeaways):
            lines.append(f"- {_require_text(takeaway, f'key_takeaways[{index}]')}")
        lines.append("")

    lines.extend([f"## {labels['chapters']}", ""])
    for index, chapter in enumerate(chapters):
        if not isinstance(chapter, dict):
            raise ValueError(f"chapters[{index}] 必须是对象。")
        lines.extend(_render_mixed_chapter(chapter, index, transcript_segments, language))
    return "\n".join(lines).strip() + "\n"


def _render_knowledge_card(card: dict[str, Any], index: int, labels: dict[str, str]) -> list[str]:
    """把单张知识卡渲染为 Markdown 行列表（不含首尾换行的纯行序列）。

    Args:
        card: 知识卡 dict。
        index: 卡在父列表中的下标，用于错误信息定位。

    Returns:
        多行字符串列表，由调用方负责 `\\n` 拼接。

    Raises:
        ValueError: 必填字段缺失或类型不匹配时抛出。
    """
    title = _require_text(card.get("title"), f"cards[{index}].title")
    kind = _require_text(card.get("kind"), f"cards[{index}].kind")
    summary = _require_text(card.get("summary"), f"cards[{index}].summary")
    details = _require_text(card.get("details"), f"cards[{index}].details")
    tags = _require_text_list(card.get("tags"), f"cards[{index}].tags")
    keywords = _require_text_list(card.get("keywords"), f"cards[{index}].keywords")

    colon = "：" if labels is _LABELS["zh"] else ": "
    separator = labels["list_sep"]
    lines = [f"## {title}", "", f"- {labels['kind']}{colon}{kind}"]
    if tags:
        lines.append(f"- {labels['tags']}{colon}{separator.join(tags)}")
    if keywords:
        lines.append(f"- {labels['keywords']}{colon}{separator.join(keywords)}")
    lines.extend(["", f"### {labels['summary']}", summary, "", f"### {labels['details']}", details, ""])
    return lines


def _render_note(note: dict[str, Any], index: int, labels: dict[str, str]) -> list[str]:
    """把单条笔记渲染为 Markdown 行列表。

    Args:
        note: 笔记 dict。
        index: 笔记在父列表中的下标，用于错误信息定位。

    Returns:
        多行字符串列表，由调用方负责 `\\n` 拼接。

    Raises:
        ValueError: 必填字段缺失或类型不匹配时抛出。
    """
    title = _require_text(note.get("title"), f"notes[{index}].title")
    content = _require_text(note.get("content"), f"notes[{index}].content")
    source = _require_text(note.get("source"), f"notes[{index}].source")
    created_at = _require_text(note.get("created_at"), f"notes[{index}].created_at")
    updated_at = _require_text(note.get("updated_at"), f"notes[{index}].updated_at")
    colon = "：" if labels is _LABELS["zh"] else ": "
    return [
        f"## {title}",
        "",
        f"- {labels['source']}{colon}{source}",
        f"- {labels['created_at']}{colon}{created_at}",
        f"- {labels['updated_at']}{colon}{updated_at}",
        "",
        readable_note_content(content, frame_label="视频画面" if labels is _LABELS["zh"] else "Frame"),
        "",
    ]


def _render_mixed_chapter(
    chapter: dict[str, Any], index: int, transcript_segments: list[object], language: str = "zh",
) -> list[str]:
    """把单章节渲染为 Markdown 行列表，含要点列表与可选的原文折叠区。

    原文折叠区只在「章节时间区间内能匹配到转写片段」时出现；
    匹配的判定使用片段起止时间与章节起止时间的区间相交，而非严格相等。

    Args:
        chapter: 章节 dict，含 `title`/`start_seconds`/`end_seconds`/`summary`/`key_points`。
        index: 章节在父列表中的下标，用于错误信息定位。
        transcript_segments: 完整转写片段列表（未限定范围）。

    Returns:
        多行字符串列表，由调用方负责 `\\n` 拼接。

    Raises:
        ValueError: 必填字段缺失或类型不匹配时抛出。
    """
    title = _require_text(chapter.get("title"), f"chapters[{index}].title")
    start = _require_number(chapter.get("start_seconds"), f"chapters[{index}].start_seconds")
    end = _require_number(chapter.get("end_seconds"), f"chapters[{index}].end_seconds")
    summary = _require_text(chapter.get("summary"), f"chapters[{index}].summary")
    key_points = _require_text_list(chapter.get("key_points"), f"chapters[{index}].key_points")
    chapter_segments = _segments_in_range(transcript_segments, start, end)

    lines = [
        f"### Chapter {index + 1}" if language == "en" else f"### 第 {index + 1} 章",
        "",
        f"#### {title}",
        "",
        f"{format_timestamp(start)} - {format_timestamp(end)}",
        "",
        summary,
        "",
    ]
    for point in key_points:
        lines.append(f"- {point}")
    if key_points:
        lines.append("")
    if chapter_segments:
        lines.extend(
            [
                "<details>",
                f"<summary>{_LABELS[language]['show_chapter_transcript']}</summary>",
                "",
                f"{len(chapter_segments)} transcript segment{'' if len(chapter_segments) == 1 else 's'}" if language == "en" else f"{len(chapter_segments)} 段转写",
                "",
            ]
        )
        for segment in chapter_segments:
            lines.append(
                f"- {format_timestamp(segment['start_seconds'])} - "
                f"{format_timestamp(segment['end_seconds'])} {segment['text']}"
            )
        lines.extend(["", "</details>", ""])
    return lines


def _segments_in_range(segments: list[object], start: float, end: float) -> list[dict[str, Any]]:
    """筛选与给定时间区间有交集的转写片段。

    只要片段与 `[start, end]` 有任意重叠即视为「在范围内」；
    返回的字典仅保留 `start_seconds`/`end_seconds`/`text` 三个字段。

    Args:
        segments: 待筛选的转写片段列表。
        start: 区间起（秒，含）。
        end: 区间止（秒，含）。

    Returns:
        落入区间内的转写片段列表，按输入顺序排列。

    Raises:
        ValueError: 片段结构非法或必填字段类型不匹配时抛出。
    """
    result: list[dict[str, Any]] = []
    for index, item in enumerate(segments):
        if not isinstance(item, dict):
            raise ValueError(f"segments[{index}] 必须是对象。")
        segment_start = _require_number(item.get("start_seconds"), f"segments[{index}].start_seconds")
        segment_end = _require_number(item.get("end_seconds"), f"segments[{index}].end_seconds")
        text = _require_text(item.get("text"), f"segments[{index}].text")
        if segment_end < start or segment_start > end:
            continue
        result.append({"start_seconds": segment_start, "end_seconds": segment_end, "text": text})
    return result


def _require_text(value: object, label: str) -> str:
    """校验 `value` 是非空字符串，自动 `strip`。

    Args:
        value: 待校验值。
        label: 字段路径，仅用于错误信息展示。

    Returns:
        去除首尾空白后的字符串。

    Raises:
        ValueError: `value` 不是字符串或去除空白后为空时抛出。
    """
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} 必须是非空字符串。")
    return value.strip()


def _require_number(value: object, label: str) -> float:
    """校验 `value` 是 `int` 或 `float`，并归一为 `float`。

    Args:
        value: 待校验值。
        label: 字段路径，仅用于错误信息展示。

    Returns:
        转成 `float` 后的值。

    Raises:
        ValueError: `value` 不是 `int`/`float`（不含 `bool`）时抛出。
    """
    if not isinstance(value, int | float):
        raise ValueError(f"{label} 必须是数字。")
    return float(value)


def _require_list(value: object, label: str) -> list[object]:
    """校验 `value` 是 `list`（不做元素层面的校验）。

    Args:
        value: 待校验值。
        label: 字段路径，仅用于错误信息展示。

    Returns:
        原样的 `list`。

    Raises:
        ValueError: `value` 不是 `list` 时抛出。
    """
    if not isinstance(value, list):
        raise ValueError(f"{label} 必须是数组。")
    return value


def _require_text_list(value: object, label: str) -> list[str]:
    """校验 `value` 是元素皆为非空字符串的 `list[str]`。

    Args:
        value: 待校验值。
        label: 字段路径，用于错误信息展示；下标会拼成 `label[0]` 形式。

    Returns:
        已 `strip` 的字符串列表。

    Raises:
        ValueError: `value` 不是列表，或任一元素不是非空字符串时抛出。
    """
    items = _require_list(value, label)
    result = []
    for index, item in enumerate(items):
        result.append(_require_text(item, f"{label}[{index}]"))
    return result
