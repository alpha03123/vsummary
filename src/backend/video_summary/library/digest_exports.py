"""Readable, standalone exports with no workspace-only link targets."""
import base64
import re
from io import BytesIO
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, unquote

from markdown_it import MarkdownIt
from PIL import Image

from .note_images import format_note_image_label as timestamp


def _label(row, seconds):
    label = row["title"] if row else "视频已移除"
    if seconds is None:
        return label
    label += " " + timestamp(seconds)
    url = urlsplit((row or {}).get("source_url") or "")
    if url.scheme == "https" and url.hostname in {"www.bilibili.com", "www.youtube.com", "youtu.be"}:
        args = dict(parse_qsl(url.query))
        args["t"] = str(int(seconds))
        return f"[{label}](<{url._replace(query=urlencode(args)).geturl()}>)"
    return label


def digest_markdown(payload, rows):
    lookup = {r["video_id"]: r for r in rows}

    def paragraphs(section):
        for item in section["insights"]:
            links = [_label(lookup.get(s["video_id"]), s["start_seconds"]) for s in item["sources"]]
            yield "- " + item["text"] + "  \n  " + " · ".join(links)

    return "\n\n".join([payload["intro"], *paragraphs(payload)] + [
        line for g in payload["groups"] for line in ("## " + g["title"], g["summary"], *paragraphs(g))
    ])


def _picture(workspace, vid, image):
    filename = unquote(urlsplit(image["url"]).path.rsplit("/", 1)[1])
    if Path(filename).name != filename or Path(filename).suffix.lower() != ".jpg":
        raise ValueError("无效的章节画面文件名。")
    path = workspace.materialize_artifact(video_id=vid, kind="screenshot", filename=filename)
    if not path:
        raise FileNotFoundError("章节截图不存在，请检查视频资源。")
    buf = BytesIO()
    with Image.open(path) as frame:
        frame.thumbnail((480, 480))
        frame.convert("RGB").save(buf, "JPEG", quality=80)
    encoded = base64.b64encode(buf.getvalue()).decode("ascii")
    return f'<img alt="章节画面" src="data:image/jpeg;base64,{encoded}">'


def export_digest(source, episodes, workspace, *, html):
    rows = {r["video_id"]: r for r in source.summaries}
    pending = {e["video_id"]: e for e in episodes}
    payload = source.payload
    render = MarkdownIt("commonmark", {"html": False}).render if html else str
    parts = [render("# " + source.title)]
    if payload:
        parts.append(render(digest_markdown({**payload, "groups": []}, source.summaries)))
    else:
        parts.append(render(re.sub(r"\[([^]]+)\]\(#video-[^)]+\)", r"\1", source.content)))

    def episode(vid):
        preview = pending.pop(vid, None)
        if not preview:
            return
        row = rows[vid]
        duration = row.get("duration_ms") or (row.get("duration_seconds") or 0) * 1000
        heading = row["title"] + (" · " + timestamp(duration / 1000) if duration else "")
        parts.append(render("### " + heading + "\n\n" + preview["text"]))
        for image in preview["images"][:1 if html and len(rows) > 20 else 2]:
            if html:
                parts.append(_picture(workspace, vid, image))
            if image["start_seconds"] is not None:
                parts.append(render(_label(row, image["start_seconds"])))

    for group in (payload or {}).get("groups", []):
        parts.append(render(digest_markdown({"intro": "", "insights": [], "groups": [group]}, source.summaries)))
        for vid in group["episodes"]:
            episode(vid)
    for vid in list(pending):
        episode(vid)
    body = "\n\n".join(parts)
    if not html:
        return body
    return ('<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            '<style>body{color-scheme:light dark;background:Canvas;color:CanvasText;max-width:48rem;margin:2rem auto;'
            'font:16px/1.75 system-ui;padding:0 1rem;overflow-wrap:anywhere}img{max-width:100%;border-radius:10px}'
            'h2,h3,img{break-after:avoid}h2{border-top:1px solid #8886;padding-top:1em}</style>' + body)
