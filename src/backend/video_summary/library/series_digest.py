"""Join generated cross-video insights to the current episode summaries."""

import re
import unicodedata
from typing import Annotated, Literal

from pydantic import BaseModel, Field, PositiveInt, StringConstraints

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Reference(BaseModel):
    ref: PositiveInt
    c: PositiveInt | None = None


class Insight(BaseModel):
    text: Text
    sources: list[Reference] = Field(min_length=2)


class Group(BaseModel):
    title: Text
    summary: Text
    episodes: list[PositiveInt] = Field(min_length=1)
    insights: list[Insight] = Field(default_factory=list, max_length=4)


class Digest(BaseModel):
    kind: Literal["course", "topic", "mixed"]
    intro: Text
    insights: list[Insight] = Field(default_factory=list, max_length=4)
    groups: list[Group] = Field(default_factory=list, max_length=8)
    key_chapters: dict[PositiveInt, list[PositiveInt]] = Field(default_factory=dict)


def _episode_key(title):
    title = unicodedata.normalize("NFKC", title)
    match = (re.search(r"第\s*(\d+)\s*[集话期讲课章节回]", title)
             or re.search(r"(?:^|[^a-z])(?:ep|p)\.?\s*(\d+)", title, re.I)
             or re.match(r"\s*(\d+(?:[.\-_]\d+)*)", title))
    return tuple(map(int, re.split(r"[.\-_]", match[1]))) if match else ()


def episode_order(rows):
    """Match sortVideos(..., 'episode'), including provider part numbers."""
    if not rows:
        return []
    source = rows[0].get("source_id")
    if source and all(r.get("source_id") == source and r["item_index"] > 0 for r in rows):
        return sorted(rows, key=lambda r: r["item_index"])
    keys = [_episode_key(r["title"]) for r in rows]
    count = sum(bool(k) for k in keys)
    if count < 2 or count * 2 < len(rows):
        return rows
    return [row for key, row in sorted(zip(keys, rows), key=lambda pair: (not pair[0], pair[0]))]


def bind_digest(draft: Digest, rows: list[dict]) -> dict:
    def video(ref):
        if not 1 <= ref <= len(rows):
            raise ValueError(f"全局概括引用了不存在的视频编号 {ref}。")
        return rows[ref - 1]

    def chapter(row, number):
        chapters = row.get("chapters") or []
        if number > len(chapters):
            raise ValueError(f"《{row['title']}》没有第 {number} 章。")
        return chapters[number - 1]

    def source(item):
        row = video(item.ref)
        ch = chapter(row, item.c) if item.c else {}
        return dict(video_id=row["video_id"], chapter_title=ch.get("title"), start_seconds=ch.get("start_seconds"))

    def insights(items):
        result = []
        for item in items:
            if len({s.ref for s in item.sources}) < 2:
                raise ValueError("跨集要点必须引用至少两集。")
            result.append(dict(text=item.text, sources=[source(s) for s in item.sources]))
        return result

    groups = []
    if len(rows) > 5:
        refs = [n for g in draft.groups for n in g.episodes]
        expected = list(range(1, len(rows) + 1))
        if sorted(refs) != expected or (draft.kind == "course" and refs != expected):
            raise ValueError("全局概括分组有遗漏、重复或课程顺序错误。")
        for g in draft.groups:
            groups.append(dict(title=g.title, summary=g.summary, insights=insights(g.insights),
                               episodes=[video(n)["video_id"] for n in sorted(g.episodes)]))
    picks = {}
    for ref, numbers in draft.key_chapters.items():
        row = video(ref)
        if len(numbers) > 2 or any(not chapter(row, n).get("image_url") for n in numbers):
            raise ValueError(f"《{row['title']}》的关键画面选择无效。")
        picks[row["video_id"]] = sorted(set(numbers))
    return dict(schema_version=1, kind=draft.kind, intro=draft.intro, insights=insights(draft.insights),
                groups=groups, key_chapters=picks)


def episode_previews(source):
    picks = (source.payload or {}).get("key_chapters", {})
    result = []
    for row in episode_order(source.summaries):
        vid = row["video_id"]
        text = row.get("one_sentence_summary") or row.get("core_problem") or ""
        for separator in ("：", ":"):
            text = text.removeprefix(row["title"] + separator).strip()
        available = {i: ch for i, ch in enumerate(row.get("chapters") or [], 1) if ch.get("image_url")}
        current = source.saved_versions and source.saved_versions.get(vid) == source.versions[vid]
        selected = picks.get(vid, []) if current else []
        if not selected:
            def duration(i):
                ch = available[i]
                return (ch.get("end_seconds") or 0) - (ch.get("start_seconds") or 0)
            selected = sorted(sorted(available, key=duration, reverse=True)[:2])
        images = []
        for i in selected:
            ch = available[i]
            at = ch.get("image_timestamp_seconds")
            images.append(dict(url=ch["image_url"], chapter_title=ch.get("title"),
                               start_seconds=at if at is not None else ch.get("start_seconds")))
        result.append(dict(video_id=vid, text=text, images=images))
    return result
