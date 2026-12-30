"""视频库管理路由。

提供视频库的增删查改、视频总结/思维导图/知识卡的生成与导出，
以及生成进度 SSE 流的 HTTP 端点。
"""

from __future__ import annotations

from backend.core.errors import NoteVersionConflict

import asyncio
from io import BytesIO
import logging
import json
import mimetypes
from pathlib import Path
from urllib.parse import quote
from zipfile import ZIP_DEFLATED, ZipFile

from backend.api.adapters.job_status import durable_status
from backend.video_summary.library.digest_exports import export_digest
from backend.video_summary.library.series_digest import episode_previews

from fastapi import APIRouter, Body, File, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from backend.api.dependencies import JobRepositoryDep, WorkspaceServicesDep
from backend.api.schemas.contracts import (
    GenerateStudyPlanRequest,
    StudyPlanProgressRequest,
    CancelSeriesSummariesRequest,
    CreateVideoNoteRequest,
    GenerateVideoAiSummaryRequest,
    UpdateVideoAiSummaryRequest,
    GenerateMindmapRequest,
    GenerateSeriesSummariesRequest,
    GenerateVideoSummaryRequest,
    RenameTitleRequest,
    UpdateVideoNoteRequest,
    UpdateVideoSummaryRequest,
    UpdateVideoTranscriptRequest,
)
from backend.api.schemas.responses import (
    VideoChapterCardsResponse,
    VideoKnowledgeCardsResponse,
    VideoLibraryResponse,
    VideoNoteResponse,
    VideoNotesResponse,
    VideoAiSummaryResponse,
    VideoWorkspaceToolsResponse,
)
from backend.api.schemas.sse import stream_progress_events
from backend.bilibili.ytdlp_bilibili import build_video_download_task_id
from backend.video_summary.infrastructure.video_summary_runtime import AsrModelNotReadyError
from backend.video_summary.infrastructure.persistence.control_plane_repository import ControlPlaneConflictError
from backend.video_summary.domain.models import ManualTranscriptInput
from backend.video_summary.generation.usecases.generate_summary import GenerateCancelledError
from backend.video_summary.infrastructure.subtitle_transcripts import parse_srt_transcript
from backend.video_summary.library.export_filenames import clean_filename_stem, video_media_stem, video_title_stem
from backend.video_summary.library.markdown_exports import render_knowledge_cards_markdown
from backend.video_summary.library.markdown_exports import render_mixed_overview_markdown
from backend.video_summary.library.markdown_exports import render_notes_markdown
from backend.video_summary.library.markdown_exports import render_study_plan_markdown
from backend.video_summary.library.markdown_exports import render_transcript_markdown
from backend.video_summary.library.usecases.courseware import render_courseware_pdf
from backend.video_summary.library.subtitle_exports import render_srt, render_webvtt
from backend.video_summary.generation.renderers import render_markdown
from backend.video_summary.library.usecases.mutations import GenerationInProgressError
from backend.video_summary.library.usecases.summary_generation import DuplicateSeriesGenerationError
from backend.video_summary.library.usecases.summary_generation import GenerationScopeBusyError
from backend.video_summary.infrastructure.storage.mindmap_export import render_mindmap_html, render_mindmap_markdown

router = APIRouter()
digest_router = APIRouter(prefix="/api/series/{series_id}/digest")
LOGGER = logging.getLogger(__name__)


@router.get("/api/videos", response_model=VideoLibraryResponse)
def list_videos(container: WorkspaceServicesDep) -> VideoLibraryResponse:
    """GET /api/videos — 列出整个视频库（全部系列与视频）。

    返回工作区下所有系列及其视频卡片的扁平列表，
    前端据此渲染库面板的导航树。

    Args:
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        VideoLibraryResponse，含系列列表及各自下的视频卡片。
    """
    library = container.list_video_library.run()
    return VideoLibraryResponse.from_model(library)


@router.get("/api/videos/{series_id}/{video_id}/summary")
def get_video_summary(series_id: str, video_id: str, container: WorkspaceServicesDep) -> dict[str, object]:
    """GET /api/videos/{series_id}/{video_id}/summary — 获取视频的结构化总结 JSON。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        JSON 字典，含 LLM 生成的各段总结文本。

    Raises:
        HTTPException(404): 视频不存在或总结未生成。
    """
    _ensure_video_exists(container, series_id, video_id)
    video_summary = container.get_video_summary.run(series_id, video_id)
    if video_summary is None:
        raise HTTPException(status_code=404, detail=f"summary not found for video '{series_id}/{video_id}'")
    return video_summary.summary


@router.put("/api/videos/{series_id}/{video_id}/summary")
def update_video_summary(
    series_id: str,
    video_id: str,
    request: UpdateVideoSummaryRequest,
    container: WorkspaceServicesDep,
) -> dict[str, object]:
    """保存用户修订后的结构化总结。"""
    try:
        summary = container.update_video_summary.run(
            series_id,
            video_id,
            markdown=request.markdown,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if summary is None:
        raise HTTPException(status_code=404, detail=f"summary not found for video '{series_id}/{video_id}'")
    return summary.summary


@router.get("/api/videos/{series_id}/{video_id}/summary/markdown")
def get_video_summary_markdown(series_id: str, video_id: str, container: WorkspaceServicesDep) -> dict[str, str]:
    """获取可直接编辑的原始 ``summary.md``。"""
    _ensure_video_exists(container, series_id, video_id)
    summary = container.get_video_summary.run(series_id, video_id)
    if summary is None:
        raise HTTPException(status_code=404, detail=f"summary not found for video '{series_id}/{video_id}'")
    return {"markdown": render_markdown(summary.summary)}


@router.get("/api/videos/{series_id}/{video_id}/transcript")
def get_video_transcript(series_id: str, video_id: str, container: WorkspaceServicesDep) -> dict[str, object]:
    """获取可编辑的完整转写分段。"""
    _ensure_video_exists(container, series_id, video_id)
    transcript = container.get_video_transcript.run(series_id, video_id)
    if transcript is None:
        raise HTTPException(status_code=404, detail=f"transcript not found for video '{series_id}/{video_id}'")
    return {
        "title": transcript.title,
        "duration_seconds": transcript.duration_seconds,
        "segments": [
            {
                "start_seconds": segment.start_seconds,
                "end_seconds": segment.end_seconds,
                "text": segment.text,
            }
            for segment in transcript.segments
        ],
    }


@router.get("/api/videos/{series_id}/{video_id}/transcript/markdown")
def get_video_transcript_markdown(series_id: str, video_id: str, container: WorkspaceServicesDep) -> dict[str, str]:
    """获取可直接编辑的原始 Markdown 转写。"""
    _ensure_video_exists(container, series_id, video_id)
    transcript = container.get_video_transcript.run(series_id, video_id)
    if transcript is None:
        raise HTTPException(status_code=404, detail=f"transcript not found for video '{series_id}/{video_id}'")
    return {"markdown": render_transcript_markdown({
        "title": transcript.title,
        "duration_seconds": transcript.duration_seconds,
        "segments": [
            {"start_seconds": segment.start_seconds, "end_seconds": segment.end_seconds, "text": segment.text}
            for segment in transcript.segments
        ],
    })}


@router.get("/api/videos/{series_id}/{video_id}/subtitles.vtt")
def get_video_subtitles_webvtt(series_id: str, video_id: str, container: WorkspaceServicesDep) -> Response:
    """将当前工作区转写作为浏览器可加载的 WebVTT 字幕轨道返回。"""
    _ensure_video_exists(container, series_id, video_id)
    transcript = container.get_video_transcript.run(series_id, video_id)
    if transcript is None or not transcript.segments:
        raise HTTPException(status_code=404, detail=f"subtitles not found for video '{series_id}/{video_id}'")
    return Response(
        content=render_webvtt(transcript.segments),
        media_type="text/vtt; charset=utf-8",
        headers={"Cache-Control": "no-cache"},
    )


@router.put("/api/videos/{series_id}/{video_id}/transcript")
def update_video_transcript(
    series_id: str,
    video_id: str,
    request: UpdateVideoTranscriptRequest,
    container: WorkspaceServicesDep,
) -> dict[str, object]:
    """保存用户修订后的完整转写分段。"""
    try:
        transcript = container.update_video_transcript.run(
            series_id,
            video_id,
            markdown=request.markdown,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if transcript is None:
        raise HTTPException(status_code=404, detail=f"transcript not found for video '{series_id}/{video_id}'")
    return {
        "title": transcript.title,
        "duration_seconds": transcript.duration_seconds,
        "segments": [
            {
                "start_seconds": segment.start_seconds,
                "end_seconds": segment.end_seconds,
                "text": segment.text,
            }
            for segment in transcript.segments
        ],
    }


@router.get("/api/videos/{series_id}/{video_id}/exports/summary.md")
def export_video_summary_markdown(series_id: str, video_id: str, container: WorkspaceServicesDep) -> Response:
    """GET /api/videos/{series_id}/{video_id}/exports/summary.md — 导出总结 Markdown 文件。

    返回视频总结的 summary.md 文件下载；文件由生成阶段落盘。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        FileResponse（`text/markdown`），含 Content-Disposition 下载头。

    Raises:
        HTTPException(404): 视频不存在或 summary.md 未生成。
    """
    video = _ensure_video_exists(container, series_id, video_id)
    summary = container.get_video_summary.run(series_id, video_id)
    if summary is None:
        raise HTTPException(status_code=404, detail=f"summary markdown not found for video '{series_id}/{video_id}'")
    return _markdown_response(render_markdown(summary.summary), _export_filename(video, "概括"))


@router.get("/api/videos/{series_id}/{video_id}/exports/ai-summary.md")
def export_video_ai_summary_markdown(series_id: str, video_id: str, container: WorkspaceServicesDep) -> Response:
    """导出当前可编辑的 AI 概括 Markdown 文件。"""
    video = _ensure_video_exists(container, series_id, video_id)
    summary = container.get_video_ai_summary.run(series_id, video_id)
    if summary is None:
        raise HTTPException(status_code=404, detail=f"ai summary not found for video '{series_id}/{video_id}'")
    markdown = f"# {summary.title.strip()}\n\n{summary.content.strip()}\n"
    return _markdown_response(markdown, _export_filename(video, "AI概括"))


@router.get("/api/videos/{series_id}/{video_id}/exports/summary-with-screenshots.zip")
def export_video_summary_with_screenshots(series_id: str, video_id: str, container: WorkspaceServicesDep) -> Response:
    """导出概况 Markdown 与章节截图，保持相对图片链接可离线读取。"""
    video = _ensure_video_exists(container, series_id, video_id)
    summary = container.get_video_summary.run(series_id, video_id)
    screenshots = container.linked_series_workspace.list_artifacts(video_id=video_id, kind="screenshot")
    if summary is None or not screenshots:
        raise HTTPException(status_code=404, detail=f"summary screenshots not found for video '{series_id}/{video_id}'")
    buffer = BytesIO()
    with ZipFile(buffer, "w", compression=ZIP_DEFLATED) as archive:
        archive.writestr("summary.md", render_markdown(summary.summary).encode("utf-8"))
        for screenshot in screenshots:
            archive.write(screenshot, f"screenshots/{screenshot.name}")
    return _zip_response(buffer.getvalue(), _export_filename(video, "概括与截图", ".zip"))


@router.get("/api/videos/{series_id}/{video_id}/screenshots/{filename}")
def get_video_summary_screenshot(
    series_id: str,
    video_id: str,
    filename: str,
    container: WorkspaceServicesDep,
) -> FileResponse:
    """返回已随概况成功提交的章节截图。"""
    if Path(filename).name != filename or Path(filename).suffix.lower() != ".jpg":
        raise HTTPException(status_code=404, detail="screenshot not found")
    _ensure_video_exists(container, series_id, video_id)
    screenshot = container.linked_series_workspace.materialize_artifact(video_id=video_id, kind="screenshot", filename=filename)
    if screenshot is None:
        raise HTTPException(status_code=404, detail="screenshot not found")
    return FileResponse(screenshot, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.get("/api/videos/{series_id}/{video_id}/cover")
def get_video_cover(series_id: str, video_id: str, container: WorkspaceServicesDep) -> FileResponse:
    """返回视频封面：优先平台封面的本地副本，其次第一章截图。"""
    _ensure_video_exists(container, series_id, video_id)
    workspace = container.linked_series_workspace
    cover = (workspace.materialize_artifact(video_id=video_id, kind="cover", filename="cover.jpg")
             or workspace.materialize_artifact(video_id=video_id, kind="screenshot", filename="chapter-01.jpg"))
    if cover is None:
        raise HTTPException(status_code=404, detail="cover not found")
    # The library links covers with a content hash, so a changed cover arrives under a new URL.
    return FileResponse(cover, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=604800"})


@router.get("/api/videos/{series_id}/{video_id}/frames/{filename}")
def get_video_note_frame(
    series_id: str,
    video_id: str,
    filename: str,
    container: WorkspaceServicesDep,
) -> FileResponse:
    """返回由笔记图片标记按时间抽取的共享视频帧。"""
    if Path(filename).name != filename or Path(filename).suffix.lower() != ".jpg":
        raise HTTPException(status_code=404, detail="frame not found")
    _ensure_video_exists(container, series_id, video_id)
    frame = container.linked_series_workspace.materialize_artifact(video_id=video_id, kind="note_frame", filename=filename)
    if frame is None:
        raise HTTPException(status_code=404, detail="frame not found")
    return FileResponse(frame, media_type="image/jpeg")


@router.get("/api/videos/{series_id}/{video_id}/exports/video")
def export_video_source(series_id: str, video_id: str, container: WorkspaceServicesDep) -> FileResponse:
    """GET /api/videos/{series_id}/{video_id}/exports/video — 下载原始视频文件。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        FileResponse，MIME 类型根据文件后缀自动推断。

    Raises:
        HTTPException(404): 视频不存在。
    """
    source = _require_video_source(container, series_id, video_id)
    _ensure_source_media_available(source)
    media_type, _ = mimetypes.guess_type(source.source_path.name)
    return FileResponse(
        source.source_path,
        media_type=media_type or "application/octet-stream",
        filename=_media_filename(
            _ensure_video_exists(container, series_id, video_id), source.source_path.suffix
        ),
    )


@router.get("/api/videos/{series_id}/{video_id}/exports/transcript.md")
def export_video_transcript_markdown(series_id: str, video_id: str, container: WorkspaceServicesDep) -> Response:
    """GET /api/videos/{series_id}/{video_id}/exports/transcript.md — 导出转写 Markdown 文件。

    将转写 JSON 渲染为带时间戳的 Markdown 文本后返回下载。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        Response（`text/markdown`），含 Content-Disposition 下载头。

    Raises:
        HTTPException(404): 视频或转写不存在。
    """
    video = _ensure_video_exists(container, series_id, video_id)
    transcript = container.get_video_transcript.run(series_id, video_id)
    if transcript is None:
        raise HTTPException(status_code=404, detail=f"transcript not found for video '{series_id}/{video_id}'")
    markdown = render_transcript_markdown({"title": transcript.title, "duration_seconds": transcript.duration_seconds, "segments": [{"start_seconds": item.start_seconds, "end_seconds": item.end_seconds, "text": item.text} for item in transcript.segments]})
    return _markdown_response(markdown, _export_filename(video, "转写稿"))


@router.get("/api/videos/{series_id}/{video_id}/exports/subtitles.srt")
def export_video_subtitles_srt(series_id: str, video_id: str, container: WorkspaceServicesDep) -> Response:
    """GET /api/videos/{series_id}/{video_id}/exports/subtitles.srt — 导出标准 SRT 字幕。"""
    video = _ensure_video_exists(container, series_id, video_id)
    transcript = container.get_video_transcript.run(series_id, video_id)
    if transcript is None or not transcript.segments:
        raise HTTPException(status_code=404, detail=f"subtitles not found for video '{series_id}/{video_id}'")
    return Response(
        content=render_srt(transcript.segments),
        media_type="application/x-subrip; charset=utf-8",
        headers={"Content-Disposition": _content_disposition_attachment(_media_filename(video, ".srt"))},
    )


@router.get("/api/videos/{series_id}/{video_id}/exports/mixed.md")
def export_video_mixed_markdown(series_id: str, video_id: str, container: WorkspaceServicesDep) -> Response:
    """GET /api/videos/{series_id}/{video_id}/exports/mixed.md — 导出混合综述 Markdown。

    将总结 JSON 与转写 JSON 合并渲染为一份完整 Markdown 后返回下载。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        Response（`text/markdown`），含 Content-Disposition 下载头。

    Raises:
        HTTPException(404): 总结或转写不存在。
    """
    video = _ensure_video_exists(container, series_id, video_id)
    summary = container.get_video_summary.run(series_id, video_id)
    transcript = container.get_video_transcript.run(series_id, video_id)
    if summary is None:
        raise HTTPException(status_code=404, detail=f"summary not found for video '{series_id}/{video_id}'")
    if transcript is None:
        raise HTTPException(status_code=404, detail=f"transcript not found for video '{series_id}/{video_id}'")
    markdown = render_mixed_overview_markdown(summary.summary, {"title": transcript.title, "duration_seconds": transcript.duration_seconds, "segments": [{"start_seconds": item.start_seconds, "end_seconds": item.end_seconds, "text": item.text} for item in transcript.segments]})
    return _markdown_response(markdown, _export_filename(video, "概括与转写"))


@router.get("/api/videos/{series_id}/{video_id}/exports/knowledge-cards.md")
def export_video_knowledge_cards_markdown(series_id: str, video_id: str, container: WorkspaceServicesDep) -> Response:
    """GET /api/videos/{series_id}/{video_id}/exports/knowledge-cards.md — 导出知识卡 Markdown。

    将知识卡 JSON 渲染为 Markdown 文本后返回下载。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        Response（`text/markdown`），含 Content-Disposition 下载头。

    Raises:
        HTTPException(404): 知识卡未生成。
    """
    video = _ensure_video_exists(container, series_id, video_id)
    cards = container.get_video_cards.run(series_id, video_id)
    if cards is None or not cards.cards:
        raise HTTPException(status_code=404, detail=f"knowledge cards not found for video '{series_id}/{video_id}'")
    markdown = render_knowledge_cards_markdown({"title": cards.title, "cards": [item.__dict__ for item in cards.cards]})
    return _markdown_response(markdown, _export_filename(video, "知识卡片"))


@router.get("/api/videos/{series_id}/{video_id}/exports/notes.md")
def export_video_notes_markdown(series_id: str, video_id: str, container: WorkspaceServicesDep) -> Response:
    """GET /api/videos/{series_id}/{video_id}/exports/notes.md — 导出笔记 Markdown。

    将用户/AI 笔记渲染为 Markdown 文本后返回下载。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        Response（`text/markdown`），含 Content-Disposition 下载头。

    Raises:
        HTTPException(404): 视频或笔记不存在。
    """
    video = _ensure_video_exists(container, series_id, video_id)
    notes = container.get_video_notes.run(series_id, video_id)
    if notes is None or not notes.notes:
        raise HTTPException(status_code=404, detail=f"notes not found for video '{series_id}/{video_id}'")
    markdown = render_notes_markdown(notes.title, {"notes": [item.__dict__ for item in notes.notes]})
    return _markdown_response(markdown, _export_filename(video, "笔记"))


@router.get("/api/videos/{series_id}/{video_id}/mindmap")
def get_video_mindmap(series_id: str, video_id: str, container: WorkspaceServicesDep) -> dict[str, object]:
    """GET /api/videos/{series_id}/{video_id}/mindmap — 获取视频的思维导图 JSON。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        JSON 字典，含思维导图节点树。

    Raises:
        HTTPException(404): 视频或思维导图不存在。
    """
    _ensure_video_exists(container, series_id, video_id)
    video_mindmap = container.get_video_mindmap.run(series_id, video_id)
    if video_mindmap is None:
        raise HTTPException(status_code=404, detail=f"mindmap not found for video '{series_id}/{video_id}'")
    return video_mindmap.mindmap


@router.get("/api/videos/{series_id}/{video_id}/mindmap/export")
def export_video_mindmap(series_id: str, video_id: str, format: str = "md", container: WorkspaceServicesDep = None):
    """GET /api/videos/{series_id}/{video_id}/mindmap/export?format=md|html — 导出思维导图。"""
    if format not in ("md", "html"):
        raise HTTPException(status_code=400, detail=f"不支持的导出格式: {format}，仅支持 md / html")
    _ensure_video_exists(container, series_id, video_id)
    video_mindmap = container.get_video_mindmap.run(series_id, video_id)
    if video_mindmap is None:
        raise HTTPException(status_code=404, detail=f"mindmap not found for video '{series_id}/{video_id}'")
    if format == "html":
        content = render_mindmap_html(video_mindmap.mindmap, video_mindmap.title)
        filename = f"{clean_filename_stem(video_mindmap.title)}-思维导图.html"
        return _html_response(content, filename)
    markdown = render_mindmap_markdown(video_mindmap.mindmap)
    filename = f"{clean_filename_stem(video_mindmap.title)}-思维导图.md"
    return _markdown_response(markdown, filename)


@router.get("/api/videos/{series_id}/{video_id}/cards", response_model=VideoChapterCardsResponse)
def get_video_cards(series_id: str, video_id: str, container: WorkspaceServicesDep) -> VideoChapterCardsResponse:
    """GET /api/videos/{series_id}/{video_id}/cards — 获取视频的章节卡集合。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        VideoChapterCardsResponse，含按章节组织的卡片列表。

    Raises:
        HTTPException(404): 视频或章节卡不存在。
    """
    _ensure_video_exists(container, series_id, video_id)
    video_cards = container.get_video_chapter_cards.run(series_id, video_id)
    if video_cards is None:
        raise HTTPException(status_code=404, detail=f"cards not found for video '{series_id}/{video_id}'")
    return VideoChapterCardsResponse.from_model(video_cards)


@router.get("/api/videos/{series_id}/{video_id}/knowledge-cards", response_model=VideoKnowledgeCardsResponse)
def get_video_knowledge_cards(
    series_id: str,
    video_id: str,
    container: WorkspaceServicesDep,
) -> VideoKnowledgeCardsResponse:
    """GET /api/videos/{series_id}/{video_id}/knowledge-cards — 获取视频的知识卡集合。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        VideoKnowledgeCardsResponse，含知识卡列表。

    Raises:
        HTTPException(404): 视频或知识卡不存在。
    """
    _ensure_video_exists(container, series_id, video_id)
    video_cards = container.get_video_cards.run(series_id, video_id)
    if video_cards is None:
        raise HTTPException(status_code=404, detail=f"knowledge cards not found for video '{series_id}/{video_id}'")
    return VideoKnowledgeCardsResponse.from_model(video_cards)


@router.post("/api/videos/{series_id}/{video_id}/knowledge-cards/generate")
def generate_video_knowledge_cards(
    series_id: str,
    video_id: str,
    container: WorkspaceServicesDep,
    job_repository: JobRepositoryDep,
) -> JSONResponse:
    """POST /api/videos/{series_id}/{video_id}/knowledge-cards/generate — 生成视频知识卡。

    基于已有总结调用 LLM 生成知识卡列表并落盘；
    要求视频总结已存在。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        VideoKnowledgeCardsResponse，含生成的知识卡列表。

    Raises:
        HTTPException(400): 输入参数或配置无效。
        HTTPException(404): 总结未生成。
        HTTPException(503): LLM 调用失败。
    """
    _ensure_video_exists(container, series_id, video_id)
    try:
        submitted = job_repository.submit(
            workspace_id=container.workspace_id,
            resource_type="video",
            resource_id=video_id,
            operation="generate_video_knowledge_cards",
            request_payload={"series_id": series_id, "video_id": video_id},
            active_key=f"video:{video_id}:generate_video_knowledge_cards",
            idempotency_scope_id=None,
            idempotency_key=None,
        )
    except ControlPlaneConflictError as error:
        active = job_repository.active_for_resource(
            workspace_id=container.workspace_id,
            resource_id=video_id,
            operation="generate_video_knowledge_cards",
        )
        if active is None:
            raise HTTPException(status_code=409, detail=str(error)) from error
        submitted = active
    return JSONResponse(
        status_code=202,
        content={
            "job_id": submitted.id,
            "status": submitted.status,
            "resource": {"type": "video", "id": video_id},
            "status_url": f"/api/jobs/{submitted.id}",
            "events_url": f"/api/jobs/{submitted.id}/events",
        },
    )


@router.get("/api/videos/{series_id}/{video_id}/notes", response_model=VideoNotesResponse)
def get_video_notes(series_id: str, video_id: str, container: WorkspaceServicesDep) -> VideoNotesResponse:
    """GET /api/videos/{series_id}/{video_id}/notes — 获取视频的所有笔记。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        VideoNotesResponse，含笔记列表。

    Raises:
        HTTPException(404): 视频不存在。
    """
    video_notes = container.get_video_notes.run(series_id, video_id)
    if video_notes is None:
        raise HTTPException(status_code=404, detail=f"未找到该视频，可能尚未下载：{series_id}/{video_id}")
    return VideoNotesResponse.from_model(video_notes)


@router.get("/api/series/{series_id}/notes")
def get_series_notes(series_id: str, container: WorkspaceServicesDep) -> dict[str, object]:
    """GET /api/series/{series_id}/notes — 系列内所有视频的手写笔记，只含有笔记的视频。"""
    videos = container.linked_series_workspace.get_series_notes(series_id)
    if videos is None:
        raise HTTPException(status_code=404, detail=f"series not found '{series_id}'")
    return {"series_id": series_id, "videos": [VideoNotesResponse.from_model(item).model_dump() for item in videos]}


@router.get("/api/videos/{series_id}/{video_id}/ai-summary", response_model=VideoAiSummaryResponse)
def get_video_ai_summary(series_id: str, video_id: str, container: WorkspaceServicesDep) -> VideoAiSummaryResponse:
    summary = container.get_video_ai_summary.run(series_id, video_id)
    if summary is None:
        raise HTTPException(status_code=404, detail=f"ai summary not found for video '{series_id}/{video_id}'")
    return VideoAiSummaryResponse.from_model(summary)


@router.post("/api/videos/{series_id}/{video_id}/ai-summary/generate")
def generate_video_ai_summary(
    series_id: str,
    video_id: str,
    container: WorkspaceServicesDep,
    job_repository: JobRepositoryDep,
    request: GenerateVideoAiSummaryRequest = Body(default_factory=GenerateVideoAiSummaryRequest),
) -> JSONResponse:
    try:
        submitted = job_repository.submit(
            workspace_id=container.workspace_id,
            resource_type="video",
            resource_id=video_id,
            operation="generate_video_ai_summary",
            request_payload={"series_id": series_id, "video_id": video_id, "template": request.template},
            active_key=f"video:{video_id}:generate_video_ai_summary",
            idempotency_scope_id=None,
            idempotency_key=None,
        )
    except ControlPlaneConflictError as error:
        active = job_repository.active_for_resource(
            workspace_id=container.workspace_id,
            resource_id=video_id,
            operation="generate_video_ai_summary",
        )
        if active is None:
            raise HTTPException(status_code=409, detail=str(error)) from error
        submitted = active
    return JSONResponse(
        status_code=202,
        content={
            "job_id": submitted.id,
            "status": submitted.status,
            "resource": {"type": "video", "id": video_id},
            "status_url": f"/api/jobs/{submitted.id}",
            "events_url": f"/api/jobs/{submitted.id}/events",
        },
    )


@router.put("/api/videos/{series_id}/{video_id}/ai-summary", response_model=VideoAiSummaryResponse)
def update_video_ai_summary(
    series_id: str,
    video_id: str,
    request: UpdateVideoAiSummaryRequest,
    container: WorkspaceServicesDep,
) -> VideoAiSummaryResponse:
    try:
        summary = container.update_video_ai_summary.run(
            series_id,
            video_id,
            title=request.title,
            content=request.content,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if summary is None:
        raise HTTPException(status_code=404, detail=f"ai summary not found for video '{series_id}/{video_id}'")
    return VideoAiSummaryResponse.from_model(summary)


@router.post("/api/videos/{series_id}/{video_id}/notes", response_model=VideoNoteResponse)
def create_video_note(
    series_id: str,
    video_id: str,
    request: CreateVideoNoteRequest,
    container: WorkspaceServicesDep,
) -> VideoNoteResponse:
    """POST /api/videos/{series_id}/{video_id}/notes — 为视频新增一条笔记。

    笔记来源（用户手写 vs AI 生成）通过 `source` 字段区分。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        request: 包含 title、content 和 source 的请求体。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        VideoNoteResponse，含分配 ID 与时间戳。

    Raises:
        HTTPException(400): 输入参数无效。
        HTTPException(404): 视频不存在。
    """
    if request.source != "manual":
        raise HTTPException(status_code=400, detail="个人笔记只支持 manual 来源；请使用 AI 概括接口。")
    try:
        note = container.create_video_note.run(
            series_id,
            video_id,
            title=request.title,
            content=request.content,
            source=request.source,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    if note is None:
        raise HTTPException(status_code=404, detail=f"未找到该视频，可能尚未下载：{series_id}/{video_id}")
    return VideoNoteResponse.from_model(note)


@router.put("/api/videos/{series_id}/{video_id}/notes/{note_id}", response_model=VideoNoteResponse)
def update_video_note(
    series_id: str,
    video_id: str,
    note_id: str,
    request: UpdateVideoNoteRequest,
    container: WorkspaceServicesDep,
) -> VideoNoteResponse:
    """PUT /api/videos/{series_id}/{video_id}/notes/{note_id} — 更新指定笔记的标题和内容。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        note_id: 笔记 ID。
        request: 包含更新后 title 和 content 的请求体。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        VideoNoteResponse，含更新后的笔记。

    Raises:
        HTTPException(400): 输入参数无效。
        HTTPException(404): 视频或笔记不存在。
    """
    try:
        note = container.update_video_note.run(
            series_id,
            video_id,
            note_id,
            expected_version=request.expected_version,
            title=request.title,
            content=request.content,
        )
    except NoteVersionConflict as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    if note is None:
        raise HTTPException(status_code=404, detail=f"note not found '{note_id}'")
    return VideoNoteResponse.from_model(note)


@router.delete("/api/videos/{series_id}/{video_id}/notes/{note_id}")
def delete_video_note(
    series_id: str,
    video_id: str,
    note_id: str,
    container: WorkspaceServicesDep,
) -> dict[str, object]:
    """DELETE /api/videos/{series_id}/{video_id}/notes/{note_id} — 删除指定笔记。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        note_id: 笔记 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        {"status": "deleted", "note_id": ...}

    Raises:
        HTTPException(404): 视频不存在、笔记不存在或删除失败。
    """
    deleted = container.delete_video_note.run(series_id, video_id, note_id)
    if deleted is None:
        raise HTTPException(status_code=404, detail=f"未找到该视频，可能尚未下载：{series_id}/{video_id}")
    if deleted is False:
        raise HTTPException(status_code=404, detail=f"note not found '{note_id}'")
    return {"status": "deleted", "note_id": note_id}


@router.get("/api/videos/{series_id}/{video_id}/tools", response_model=VideoWorkspaceToolsResponse)
def get_video_tools(series_id: str, video_id: str, container: WorkspaceServicesDep) -> VideoWorkspaceToolsResponse:
    """GET /api/videos/{series_id}/{video_id}/tools — 获取视频工作区工具栏的完整状态。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        VideoWorkspaceToolsResponse，含各功能模块的就绪/不可用状态。

    Raises:
        HTTPException(404): 视频不存在。
    """
    video_tools = container.get_video_workspace_tools.run(series_id, video_id)
    if video_tools is None:
        raise HTTPException(status_code=404, detail=f"未找到该视频，可能尚未下载：{series_id}/{video_id}")
    return VideoWorkspaceToolsResponse.from_model(video_tools)


@router.get("/api/videos/{series_id}/{video_id}/preview")
def preview_video(series_id: str, video_id: str, container: WorkspaceServicesDep) -> FileResponse:
    """GET /api/videos/{series_id}/{video_id}/preview — 获取视频源文件用于浏览器预览。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        FileResponse，优先返回无损重封装后的快速起播预览文件。

    Raises:
        HTTPException(404): 视频不存在。
    """
    source = container.linked_series_workspace.get_video_preview_source(series_id, video_id)
    if source is None:
        raise HTTPException(status_code=404, detail=f"未找到该视频，可能尚未下载：{series_id}/{video_id}")
    _ensure_source_media_available(source)
    return FileResponse(source.source_path)


@router.post("/api/videos/{series_id}/{video_id}/generate")
async def generate_video_summary(
    series_id: str,
    video_id: str,
    http_request: Request,
    request: GenerateVideoSummaryRequest | None = None,
    container: WorkspaceServicesDep = None,
    job_repository: JobRepositoryDep = None,
) -> JSONResponse:
    """POST /api/videos/{series_id}/{video_id}/generate — 触发单个视频的总结生成。

    异步执行全流程：ASR 转写 → LLM 总结 → 思维导图 → 落盘；
    前端应通过对应的 SSE 进度端点订阅进度。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        request: 可选的生成参数（如 transcript_enhancement_enabled）。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        JSON 字典，含生成后的总结数据。

    Raises:
        HTTPException(400): 参数无效。
        HTTPException(404): 视频不存在。
        HTTPException(409): ASR 模型未就绪、生成被取消或 scope 忙碌。
        HTTPException(503): 生成过程发生运行时错误。
    """
    _ensure_source_media_available(_require_video_source(container, series_id, video_id))
    processing_mode = "summary" if request is None else request.processing_mode
    return _submit_video_generation_job(
        container=container,
        job_repository=job_repository,
        series_id=series_id,
        video_id=video_id,
        processing_mode=processing_mode,
        transcript_enhancement_enabled=None if request is None else request.transcript_enhancement_enabled,
        ai_summary_template="general" if request is None else request.ai_summary_template,
        idempotency_key=http_request.headers.get("Idempotency-Key"),
    )


def _submit_video_generation_job(
    *,
    container,
    job_repository,
    series_id: str,
    video_id: str,
    processing_mode: str,
    transcript_enhancement_enabled: bool | None,
    idempotency_key: str | None,
    ai_summary_template: str = "general",
    manual_transcript: dict[str, str] | None = None,
    use_saved_manual_transcript: bool = True,
) -> JSONResponse:
    operation = "generate_summary" if processing_mode == "summary" else "generate_transcript"
    request_payload = {
        "series_id": series_id,
        "video_id": video_id,
        "processing_mode": processing_mode,
        "transcript_enhancement_enabled": transcript_enhancement_enabled,
        "ai_summary_template": ai_summary_template,
        "use_saved_manual_transcript": use_saved_manual_transcript,
    }
    if manual_transcript is not None:
        request_payload["manual_transcript"] = manual_transcript
    workspace_id = container.workspace_id
    try:
        submitted = job_repository.submit(
            workspace_id=workspace_id,
            resource_type="video",
            resource_id=video_id,
            operation=operation,
            request_payload=request_payload,
            active_key=f"video:{video_id}:{operation}",
            idempotency_scope_id=workspace_id if idempotency_key else None,
            idempotency_key=idempotency_key,
        )
    except ControlPlaneConflictError as error:
        active = job_repository.active_for_resource(
            workspace_id=workspace_id,
            resource_id=video_id,
            operation=operation,
        )
        if active is None:
            raise HTTPException(status_code=409, detail=str(error)) from error
        submitted = active
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    return JSONResponse(
        status_code=202,
        content={
            "job_id": submitted.id,
            "status": submitted.status,
            "resource": {"type": "video", "id": video_id},
            "status_url": f"/api/jobs/{submitted.id}",
            "events_url": f"/api/jobs/{submitted.id}/events",
        },
    )


@router.post("/api/videos/{series_id}/{video_id}/transcript/srt-and-generate")
async def upload_srt_and_generate_video_summary(
    series_id: str,
    video_id: str,
    file: UploadFile = File(...),
    http_request: Request = None,
    container: WorkspaceServicesDep = None,
    job_repository: JobRepositoryDep = None,
) -> JSONResponse:
    """上传人工 SRT，并在同一原子生成任务中产出新的 AI 概况。"""
    filename = Path(file.filename or "").name
    if Path(filename).suffix.lower() != ".srt":
        raise HTTPException(status_code=400, detail="请选择 .srt 字幕文件")
    try:
        raw_srt = (await file.read()).decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise HTTPException(status_code=400, detail="SRT 文件必须使用 UTF-8 编码") from error
    try:
        parse_srt_transcript(raw_srt)
    except (ValueError, TypeError) as error:
        raise HTTPException(status_code=400, detail=f"SRT 解析失败：{error}") from error

    _ensure_source_media_available(_require_video_source(container, series_id, video_id))
    return _submit_video_generation_job(
        container=container,
        job_repository=job_repository,
        series_id=series_id,
        video_id=video_id,
        processing_mode="summary",
        transcript_enhancement_enabled=None,
        idempotency_key=http_request.headers.get("Idempotency-Key") if http_request is not None else None,
        manual_transcript={"raw_srt": raw_srt, "filename": filename},
    )


@router.post("/api/videos/{series_id}/{video_id}/transcript/restore-auto-and-generate")
async def restore_automatic_transcript_and_generate_video_summary(
    series_id: str,
    video_id: str,
    http_request: Request,
    container: WorkspaceServicesDep = None,
    job_repository: JobRepositoryDep = None,
) -> JSONResponse:
    """改用自动字幕/ASR 重新生成，成功后才移除当前人工 SRT。"""
    _ensure_source_media_available(_require_video_source(container, series_id, video_id))
    return _submit_video_generation_job(
        container=container,
        job_repository=job_repository,
        series_id=series_id,
        video_id=video_id,
        processing_mode="summary",
        transcript_enhancement_enabled=None,
        idempotency_key=http_request.headers.get("Idempotency-Key"),
        use_saved_manual_transcript=False,
    )


@router.post("/api/videos/{series_id}/{video_id}/generate/cancel")
async def cancel_video_summary_generation(
    series_id: str,
    video_id: str,
    container: WorkspaceServicesDep,
    job_repository: JobRepositoryDep,
) -> dict[str, object]:
    """POST /api/videos/{series_id}/{video_id}/generate/cancel — 取消正在进行的视频总结生成。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        {"status": "cancelled", "task_id": ...}
    """
    snapshot = job_repository.request_cancel_for_resource(
        workspace_id=container.workspace_id,
        resource_id=video_id,
        operation="generate_summary",
    )
    if snapshot is None:
        raise HTTPException(status_code=404, detail="no active generation job found")
    return {"status": snapshot.status, "job_id": snapshot.id}


@router.post("/api/series/{series_id}/generate")
def generate_series_summaries(
    series_id: str,
    request: GenerateSeriesSummariesRequest | None = None,
    container: WorkspaceServicesDep = None,
    job_repository: JobRepositoryDep = None,
) -> JSONResponse:
    """提交系列父 Job，由 Worker 创建每个视频的持久子 Job。"""
    processing_mode = "summary" if request is None else request.processing_mode
    try:
        series = next((item for item in container.list_video_library.run().series if item.id == series_id), None)
        if series is None:
            raise LookupError(f"series not found '{series_id}'")
        requested_video_ids = None if request is None or request.video_ids is None else list(dict.fromkeys(request.video_ids))
        pending = [
            video for video in series.videos
            if (not video.has_transcript if processing_mode == "transcript" else not video.processed)
        ]
        if requested_video_ids is not None:
            requested_set = set(requested_video_ids)
            pending = [video for video in pending if video.id in requested_set]
        for video in pending:
            if not (video.is_linked or video.status == "linked") and container.get_video_source.run(series_id, video.id) is None:
                raise HTTPException(status_code=409, detail=f"视频「{video.title}」的原媒体不可用，请重新上传后再处理。")
            if any(
                job_repository.active_for_resource(
                    workspace_id=container.workspace_id,
                    resource_id=video.id,
                    operation=operation,
                ) is not None
                for operation in ("generate_summary", "generate_transcript", "process_agent_video")
            ):
                raise ControlPlaneConflictError(f"video '{video.id}' already has an active generation task")
        request_payload: dict[str, object] = {
            "series_id": series_id,
            "processing_mode": processing_mode,
            "transcript_enhancement_enabled": None if request is None else request.transcript_enhancement_enabled,
            "run_id": None if request is None else request.run_id,
        }
        if requested_video_ids is not None:
            request_payload["video_ids"] = requested_video_ids
        submitted = job_repository.submit(
            workspace_id=container.workspace_id,
            resource_type="series",
            resource_id=series_id,
            operation="generate_series_batch",
            request_payload=request_payload,
            active_key=f"series:{series_id}:generate_series_batch",
            idempotency_scope_id=None,
            idempotency_key=None,
        )
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except ControlPlaneConflictError as error:
        active = job_repository.active_for_resource(
            workspace_id=container.workspace_id,
            resource_id=series_id,
            operation="generate_series_batch",
        )
        if active is None:
            raise HTTPException(status_code=409, detail=str(error)) from error
        submitted = active
    return JSONResponse(
        status_code=202,
        content={
            "job_id": submitted.id,
            "status": submitted.status,
            "resource": {"type": "series", "id": series_id},
            "status_url": f"/api/jobs/{submitted.id}",
            "events_url": f"/api/jobs/{submitted.id}/events",
        },
    )


@router.post("/api/series/{series_id}/generate/cancel")
async def cancel_series_summaries_generation(
    series_id: str,
    container: WorkspaceServicesDep,
    job_repository: JobRepositoryDep,
    request: CancelSeriesSummariesRequest | None = None,
) -> dict[str, object]:
    """POST /api/series/{series_id}/generate/cancel — 取消系列级批量生成。

    取消系列任务并向所有进行中的单个视频生成和链接型视频下载发送取消信号。
    若请求中的 run_id 与当前活跃 run_id 不匹配则忽略本次取消（防止误取消新批次）。

    Args:
        series_id: 系列 ID。
        container: FastAPI 依赖注入的 API 容器。
        request: 可选的 run_id 匹配参数，用于防误取消。

    Returns:
        {"status": "cancelled"/"stale", "task_id": ..., "cancelled_video_ids": [...]}
    """
    series_task_id = _build_series_task_id(series_id)
    cancelled_jobs = job_repository.request_cancel_series_generation(
        workspace_id=container.workspace_id,
        series_id=series_id,
        run_id=None if request is None else request.run_id,
    )
    if not cancelled_jobs:
        snapshot = durable_status(
            job_repository,
            workspace_id=container.workspace_id,
            resource_id=series_id,
            operations=("generate_series_batch",),
            batch=True,
        )
        return {
            "status": "cancelled" if snapshot["status"] == "idle" else snapshot["status"],
            "job_id": snapshot["job_id"],
            "task_id": series_task_id,
            "cancelled_video_ids": [],
            "cancelled_job_ids": [],
        }
    snapshot = next(
        (job for job in cancelled_jobs if job.resource_id == series_id and job.operation == "generate_series_batch"),
        cancelled_jobs[0],
    )
    return {
        "status": snapshot.status,
        "job_id": snapshot.id,
        "task_id": series_task_id,
        "cancelled_video_ids": [job.resource_id for job in cancelled_jobs if job.resource_type == "video"],
        "cancelled_job_ids": [job.id for job in cancelled_jobs],
    }


@router.post("/api/videos/{series_id}/{video_id}/mindmap/generate")
def generate_video_mindmap(
    series_id: str,
    video_id: str,
    container: WorkspaceServicesDep,
    job_repository: JobRepositoryDep,
    request: GenerateMindmapRequest = Body(default_factory=GenerateMindmapRequest),
) -> JSONResponse:
    """POST /api/videos/{series_id}/{video_id}/mindmap/generate — 生成视频思维导图。

    基于已有总结调用 LLM 生成思维导图节点树并落盘；通过 SSE 进度端点订阅实时状态。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        JSON 字典，含思维导图节点树。

    Raises:
        HTTPException(404): 总结未生成。
    """
    _ensure_video_exists(container, series_id, video_id)
    try:
        submitted = job_repository.submit(
            workspace_id=container.workspace_id,
            resource_type="video",
            resource_id=video_id,
            operation="generate_video_mindmap",
            request_payload={"series_id": series_id, "video_id": video_id, "max_depth": request.max_depth},
            active_key=f"video:{video_id}:generate_video_mindmap",
            idempotency_scope_id=None,
            idempotency_key=None,
        )
    except ControlPlaneConflictError as error:
        active = job_repository.active_for_resource(
            workspace_id=container.workspace_id,
            resource_id=video_id,
            operation="generate_video_mindmap",
        )
        if active is None:
            raise HTTPException(status_code=409, detail=str(error)) from error
        submitted = active
    return JSONResponse(
        status_code=202,
        content={
            "job_id": submitted.id,
            "status": submitted.status,
            "resource": {"type": "video", "id": video_id},
            "status_url": f"/api/jobs/{submitted.id}",
            "events_url": f"/api/jobs/{submitted.id}/events",
        },
    )


def _submit_study_plan(container, job_repository, *, resource_type: str, resource_id: str, series_id: str,
                       video_id: str | None, daily_minutes: int) -> JSONResponse:
    operation = f"generate_{resource_type}_study_plan"
    payload = {"series_id": series_id, "daily_minutes": daily_minutes, **({"video_id": video_id} if video_id else {})}
    try:
        submitted = job_repository.submit(
            workspace_id=container.workspace_id, resource_type=resource_type, resource_id=resource_id,
            operation=operation, request_payload=payload, active_key=f"{resource_type}:{resource_id}:{operation}",
            idempotency_scope_id=None, idempotency_key=None,
        )
    except ControlPlaneConflictError as error:
        active = job_repository.active_for_resource(workspace_id=container.workspace_id, resource_id=resource_id, operation=operation)
        if active is None:
            raise HTTPException(status_code=409, detail=str(error)) from error
        submitted = active
    return JSONResponse(status_code=202, content={
        "job_id": submitted.id, "status": submitted.status, "resource": {"type": resource_type, "id": resource_id},
        "status_url": f"/api/jobs/{submitted.id}", "events_url": f"/api/jobs/{submitted.id}/events",
    })


@router.get("/api/videos/{series_id}/{video_id}/study-plan")
def get_video_study_plan(series_id: str, video_id: str, container: WorkspaceServicesDep) -> dict[str, object]:
    _ensure_video_exists(container, series_id, video_id)
    plan = container.linked_series_workspace.get_video_study_plan(series_id, video_id)
    if plan is None:
        raise HTTPException(status_code=404, detail=f"study plan not found for video '{series_id}/{video_id}'")
    return plan


@router.post("/api/videos/{series_id}/{video_id}/study-plan/generate")
def generate_video_study_plan(
    series_id: str,
    video_id: str,
    container: WorkspaceServicesDep,
    job_repository: JobRepositoryDep,
    request: GenerateStudyPlanRequest = Body(default_factory=GenerateStudyPlanRequest),
) -> JSONResponse:
    _ensure_video_exists(container, series_id, video_id)
    return _submit_study_plan(container, job_repository, resource_type="video", resource_id=video_id,
        series_id=series_id, video_id=video_id, daily_minutes=request.daily_minutes)


@router.get("/api/videos/{series_id}/{video_id}/exports/study-plan.md")
def export_video_study_plan_markdown(series_id: str, video_id: str, container: WorkspaceServicesDep) -> Response:
    video = _ensure_video_exists(container, series_id, video_id)
    plan = container.linked_series_workspace.get_video_study_plan(series_id, video_id)
    if plan is None:
        raise HTTPException(status_code=404, detail=f"study plan not found for video '{series_id}/{video_id}'")
    return _markdown_response(render_study_plan_markdown(plan), _export_filename(video, "学习计划"))


def _set_study_plan_progress(container, series_id: str, video_id: str | None, request: StudyPlanProgressRequest) -> dict[str, object]:
    from backend.video_summary.infrastructure.persistence.sql_video_workspace import StudyPlanChangedError

    try:
        plan = container.linked_series_workspace.set_study_plan_progress(series_id, video_id, plan_id=request.plan_id,
            index=request.index, completed_on=request.completed_on.isoformat() if request.completed_on else None)
    except StudyPlanChangedError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except LookupError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    if plan is None:
        raise HTTPException(status_code=404, detail="study plan not found")
    return plan


@router.put("/api/videos/{series_id}/{video_id}/study-plan/progress")
def update_video_study_plan_progress(series_id: str, video_id: str, request: StudyPlanProgressRequest,
                                     container: WorkspaceServicesDep) -> dict[str, object]:
    _ensure_video_exists(container, series_id, video_id)
    return _set_study_plan_progress(container, series_id, video_id, request)


@router.put("/api/series/{series_id}/study-plan/progress")
def update_series_study_plan_progress(series_id: str, request: StudyPlanProgressRequest,
                                      container: WorkspaceServicesDep) -> dict[str, object]:
    return _set_study_plan_progress(container, series_id, None, request)


@router.get("/api/series/{series_id}/study-plan")
def get_series_study_plan(series_id: str, container: WorkspaceServicesDep) -> dict[str, object]:
    plan = container.linked_series_workspace.get_series_study_plan(series_id)
    if plan is None:
        raise HTTPException(status_code=404, detail=f"series study plan not found for '{series_id}'")
    return plan


@router.post("/api/series/{series_id}/study-plan/generate")
def generate_series_study_plan(
    series_id: str,
    container: WorkspaceServicesDep,
    job_repository: JobRepositoryDep,
    request: GenerateStudyPlanRequest = Body(default_factory=GenerateStudyPlanRequest),
) -> JSONResponse:
    return _submit_study_plan(container, job_repository, resource_type="series", resource_id=series_id,
        series_id=series_id, video_id=None, daily_minutes=request.daily_minutes)


@router.get("/api/series/{series_id}/exports/study-plan.md")
def export_series_study_plan_markdown(series_id: str, container: WorkspaceServicesDep) -> Response:
    plan = container.linked_series_workspace.get_series_study_plan(series_id)
    if plan is None:
        raise HTTPException(status_code=404, detail=f"series study plan not found for '{series_id}'")
    return _markdown_response(render_study_plan_markdown(plan), f"{clean_filename_stem(plan.get('title') or '合集')}-学习计划.md")


@router.get("/api/videos/{series_id}/{video_id}/courseware")
def get_video_courseware(series_id: str, video_id: str, container: WorkspaceServicesDep) -> dict[str, object]:
    _ensure_video_exists(container, series_id, video_id)
    deck = container.linked_series_workspace.get_video_courseware(series_id, video_id)
    if deck is None:
        raise HTTPException(status_code=404, detail=f"courseware not found for video '{series_id}/{video_id}'")
    return deck


@router.post("/api/videos/{series_id}/{video_id}/courseware/generate")
def generate_video_courseware(
    series_id: str,
    video_id: str,
    container: WorkspaceServicesDep,
    job_repository: JobRepositoryDep,
) -> JSONResponse:
    _ensure_video_exists(container, series_id, video_id)
    if container.linked_series_workspace.is_audio_only_media(series_id, video_id):
        raise HTTPException(status_code=400, detail="纯音频文件不支持提取视频课件。")
    source = container.linked_series_workspace.get_video_source(series_id, video_id)
    if source is None or not source.source_path.is_file():
        raise HTTPException(status_code=409, detail="原视频已释放或不可用，无法提取课件。")
    operation = "generate_video_courseware"
    payload = {"series_id": series_id, "video_id": video_id}
    try:
        submitted = job_repository.submit(
            workspace_id=container.workspace_id,
            resource_type="video",
            resource_id=video_id,
            operation=operation,
            request_payload=payload,
            active_key=f"video:{video_id}:{operation}",
            idempotency_scope_id=None,
            idempotency_key=None,
        )
    except ControlPlaneConflictError as error:
        active = job_repository.active_for_resource(
            workspace_id=container.workspace_id,
            resource_id=video_id,
            operation=operation,
        )
        if active is None:
            raise HTTPException(status_code=409, detail=str(error)) from error
        submitted = active
    return JSONResponse(
        status_code=202,
        content={
            "job_id": submitted.id,
            "status": submitted.status,
            "resource": {"type": "video", "id": video_id},
            "status_url": f"/api/jobs/{submitted.id}",
            "events_url": f"/api/jobs/{submitted.id}/events",
        },
    )


@router.get("/api/videos/{series_id}/{video_id}/courseware/slides/{filename}")
def get_video_courseware_slide(
    series_id: str,
    video_id: str,
    filename: str,
    container: WorkspaceServicesDep,
) -> FileResponse:
    _ensure_video_exists(container, series_id, video_id)
    slide = container.linked_series_workspace.materialize_artifact(
        video_id=video_id,
        kind="courseware_slide",
        filename=filename,
    )
    if slide is None:
        raise HTTPException(status_code=404, detail=f"courseware slide not found '{filename}'")
    return FileResponse(slide, media_type="image/webp", headers={"Cache-Control": "private, max-age=604800"})


@router.get("/api/videos/{series_id}/{video_id}/exports/courseware.pdf")
def export_video_courseware_pdf(series_id: str, video_id: str, container: WorkspaceServicesDep) -> Response:
    video = _ensure_video_exists(container, series_id, video_id)
    deck = container.linked_series_workspace.get_video_courseware(series_id, video_id)
    if deck is None:
        raise HTTPException(status_code=404, detail=f"courseware not found for video '{series_id}/{video_id}'")
    slides = deck.get("slides") if isinstance(deck.get("slides"), list) else []
    slide_paths = []
    for item in slides:
        if not isinstance(item, dict):
            continue
        filename = str(item.get("image_filename") or "")
        if not filename:
            continue
        materialized = container.linked_series_workspace.materialize_artifact(
            video_id=video_id,
            kind="courseware_slide",
            filename=filename,
        )
        if materialized is not None and materialized.is_file():
            slide_paths.append(materialized)
    if not slide_paths:
        raise HTTPException(status_code=404, detail="没有可导出的课件页面。")
    pdf_bytes = render_courseware_pdf(slide_paths)
    stem = _export_filename(video, "视频课件").removesuffix(".md")
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": _content_disposition_attachment(f"{stem}.pdf")},
    )


def _digest_source(container, series_id, *, include_summaries=False):
    source = container.linked_series_workspace.series_digest_source(series_id, include_summaries=include_summaries)
    if source is None:
        raise HTTPException(status_code=404, detail="系列不存在")
    return source


@digest_router.get("")
def get_series_digest(series_id: str, container: WorkspaceServicesDep, job_repository: JobRepositoryDep):
    job = job_repository.latest_for_resource(
        workspace_id=container.workspace_id, resource_id=series_id, operations=("generate_series_digest",),
    )
    source = _digest_source(container, series_id, include_summaries=True)
    active = job and job.status not in {"succeeded", "failed", "cancelled"}
    old, new = source.saved_versions or {}, source.versions
    changes = {"added": len(new.keys() - old.keys()), "removed": len(old.keys() - new.keys()),
               "updated": sum(old[k] != new[k] for k in old.keys() & new.keys())}
    return {"content": source.content, "payload": source.payload, "episodes": episode_previews(source),
            "changes": changes if source.stale else None, "stale": source.stale, "job_id": job.id if active else None,
            "error": job.failure_detail if job and job.status == "failed" else None}


@digest_router.post("/generate")
def generate_series_digest(series_id: str, container: WorkspaceServicesDep, job_repository: JobRepositoryDep):
    source = _digest_source(container, series_id)
    if not any(version is not None for version in source.versions.values()):
        raise HTTPException(status_code=400, detail="请先生成至少一集的 AI 概括。")
    return _submit_series_generation(container, job_repository, series_id, "generate_series_digest", {})


@digest_router.get("/export")
def export_series_digest(series_id: str, container: WorkspaceServicesDep, format: str = "md"):
    source = _digest_source(container, series_id, include_summaries=True)
    if not source.content:
        raise HTTPException(status_code=404, detail="尚未生成全局概括")
    name = f"{clean_filename_stem(source.title)}-全局概括"
    if format not in {"html", "md"}:
        raise HTTPException(status_code=400, detail="仅支持 md / html")
    body = export_digest(source, episode_previews(source), container.linked_series_workspace, html=format == "html")
    if format == "html":
        return _html_response(body, name + ".html")
    return _markdown_response(body, name + ".md")


@router.get("/api/series/{series_id}/mindmap")
def get_series_mindmap(series_id: str, container: WorkspaceServicesDep) -> dict[str, object]:
    mindmap = container.get_series_mindmap.run(series_id)
    if mindmap is None:
        raise HTTPException(status_code=404, detail=f"series mindmap not found for '{series_id}'")
    return mindmap.mindmap


@router.post("/api/series/{series_id}/mindmap/generate")
def generate_series_mindmap(
    series_id: str,
    container: WorkspaceServicesDep,
    job_repository: JobRepositoryDep,
    request: GenerateMindmapRequest = Body(default_factory=GenerateMindmapRequest),
) -> JSONResponse:
    """POST /api/series/{series_id}/mindmap/generate — 触发系列思维导图生成。

    基于系列下已生成概况的视频聚合生成思维导图；通过 SSE 进度端点订阅实时状态。
    同一系列并发请求会返回 409。

    Args:
        series_id: 系列 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        JSON 字典，含思维导图节点树。

    Raises:
        HTTPException(400): 系列下没有已生成概况的视频。
        HTTPException(409): 该系列思维导图正在生成中。
    """
    return _submit_series_generation(container, job_repository, series_id, "generate_series_mindmap",
                                     {"max_depth": request.max_depth})


def _submit_series_generation(container, job_repository, series_id, operation, options):
    try:
        submitted = job_repository.submit(
            workspace_id=container.workspace_id,
            resource_type="series",
            resource_id=series_id,
            operation=operation,
            request_payload={"series_id": series_id, **options},
            active_key=f"series:{series_id}:{operation}",
            idempotency_scope_id=None,
            idempotency_key=None,
        )
    except ControlPlaneConflictError as error:
        active = job_repository.active_for_resource(
            workspace_id=container.workspace_id,
            resource_id=series_id,
            operation=operation,
        )
        if active is None:
            raise HTTPException(status_code=409, detail=str(error)) from error
        submitted = active
    return JSONResponse(
        status_code=202,
        content={
            "job_id": submitted.id,
            "status": submitted.status,
            "resource": {"type": "series", "id": series_id},
            "status_url": f"/api/jobs/{submitted.id}",
            "events_url": f"/api/jobs/{submitted.id}/events",
        },
    )


@router.get("/api/series/{series_id}/mindmap/export")
def export_series_mindmap(series_id: str, format: str = "md", container: WorkspaceServicesDep = None):
    if format not in ("md", "html"):
        raise HTTPException(status_code=400, detail=f"不支持的导出格式: {format}，仅支持 md / html")
    mindmap = container.get_series_mindmap.run(series_id)
    if mindmap is None:
        raise HTTPException(status_code=404, detail=f"series mindmap not found for '{series_id}'")
    if format == "html":
        content = render_mindmap_html(mindmap.mindmap, mindmap.title)
        filename = f"{clean_filename_stem(mindmap.title)}-思维导图.html"
        return _html_response(content, filename)
    markdown = render_mindmap_markdown(mindmap.mindmap)
    filename = f"{clean_filename_stem(mindmap.title)}-思维导图.md"
    return _markdown_response(markdown, filename)


@router.get("/api/series/{series_id}/exports/availability")
def get_series_export_availability(
    series_id: str,
    container: WorkspaceServicesDep,
    video_ids: str = "",
) -> dict[str, object]:
    """GET /api/series/{series_id}/exports/availability — 每类批量导出能导出几个视频、缺哪些。"""
    selected_video_ids = list(dict.fromkeys(item.strip() for item in video_ids.split(",") if item.strip()))
    try:
        kinds = container.export_series_archive.availability(series_id, selected_video_ids)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return {
        "kinds": {
            item.kind: {
                "available": item.available,
                "total": item.total,
                "missing": [{"id": video.id, "title": video.title} for video in item.missing],
            }
            for item in kinds
        }
    }


@router.get("/api/series/{series_id}/exports/{export_kind}.zip")
def export_series_archive(
    series_id: str,
    export_kind: str,
    container: WorkspaceServicesDep,
    video_ids: str = "",
) -> Response:
    """GET /api/series/{series_id}/exports/{kind}.zip — 批量导出系列制品压缩包。"""
    try:
        selected_video_ids = list(dict.fromkeys(item.strip() for item in video_ids.split(",") if item.strip()))
        archive = (
            container.export_series_archive.run(series_id, export_kind, selected_video_ids)
            if selected_video_ids
            else container.export_series_archive.run(series_id, export_kind)
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return _zip_response(archive.content, archive.filename)


@router.delete("/api/series/{series_id}")
def delete_series(series_id: str, container: WorkspaceServicesDep) -> dict[str, object]:
    """DELETE /api/series/{series_id} — 删除整个系列及其全部制品。

    级联删除系列下的所有视频制品文件和 RAG 索引条目。

    Args:
        series_id: 系列 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        {"status": "deleted", "series_id": ...}

    Raises:
        HTTPException(400): 参数无效。
        HTTPException(404): 系列不存在。
        HTTPException(409): 系列下有进行中的生成任务。
    """
    try:
        deleted = container.delete_series.run(series_id)
    except GenerationInProgressError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return {"status": "deleted", "series_id": deleted.series_id}


@router.patch("/api/series/{series_id}")
def rename_series(
    series_id: str,
    request: RenameTitleRequest,
    container: WorkspaceServicesDep,
) -> dict[str, str]:
    """更新系列展示名称，不改变文件夹名称或系列 ID。"""
    try:
        renamed = container.rename_series.run(series_id, request.title)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return {"series_id": renamed.series_id, "title": renamed.title}


@router.delete("/api/videos/{series_id}/{video_id}")
def delete_video_source(series_id: str, video_id: str, container: WorkspaceServicesDep) -> dict[str, object]:
    """DELETE /api/videos/{series_id}/{video_id} — 删除单个视频及其全部制品。

    级联删除视频的制品文件（总结、转写、思维导图等）和 RAG 索引条目。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        {"status": "deleted", "series_id": ..., "video_id": ...}

    Raises:
        HTTPException(404): 视频不存在。
        HTTPException(409): 视频正在进行生成任务。
    """
    try:
        deleted = container.delete_video_source.run(series_id, video_id)
    except GenerationInProgressError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return {"status": "deleted", "series_id": deleted.series_id, "video_id": deleted.video_id}


@router.patch("/api/videos/{series_id}/{video_id}")
def rename_video(
    series_id: str,
    video_id: str,
    request: RenameTitleRequest,
    container: WorkspaceServicesDep,
) -> dict[str, str]:
    """更新视频展示名称，不重命名原媒体文件或视频 ID。"""
    try:
        renamed = container.rename_video.run(series_id, video_id, request.title)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return {"series_id": renamed.series_id, "video_id": renamed.video_id, "title": renamed.title}


@router.get("/api/videos/{series_id}/{video_id}/generate/progress")
async def stream_video_generation_progress(
    series_id: str,
    video_id: str,
    container: WorkspaceServicesDep,
) -> StreamingResponse:
    """GET /api/videos/{series_id}/{video_id}/generate/progress — 订阅单视频生成进度流（SSE）。

    以 SSE 推送视频生成的状态变化、进度百分比与详情（ASR → LLM 总结 → 落盘）；
    到达 terminal 状态后自动关闭。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        StreamingResponse（`text/event-stream`）。
    """
    task_id = _build_task_id(series_id, video_id)
    return StreamingResponse(
        stream_progress_events(
            tracker=container.generation_progress_tracker,
            task_id=task_id,
            terminal_statuses={"completed", "failed", "cancelled"},
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )


@router.get("/api/videos/{series_id}/{video_id}/generate/status")
def get_video_generation_status(
    series_id: str,
    video_id: str,
    container: WorkspaceServicesDep,
    job_repository: JobRepositoryDep,
) -> dict[str, object]:
    """GET /api/videos/{series_id}/{video_id}/generate/status — 查询单视频生成任务的当前状态（一次性快照）。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。
        container: FastAPI 依赖注入的 API 容器。

    Returns:
        {"task_id": ..., "snapshot": {status, progress, detail, ...}}
    """
    task_id = _build_task_id(series_id, video_id)
    snapshot = durable_status(job_repository,
        workspace_id=container.workspace_id,
        resource_id=video_id,
        operations=("generate_summary", "generate_transcript", "process_agent_video"),
    )
    if snapshot["job_id"] is not None:
        return {
            "task_id": task_id,
            "job_id": snapshot["job_id"],
            "snapshot": snapshot,
        }
    return {
        "task_id": task_id,
        "snapshot": container.generation_progress_tracker.get_snapshot(task_id).to_dict(),
    }


@router.get("/api/series/{series_id}/generate/progress")
async def stream_series_generation_progress(series_id: str, container: WorkspaceServicesDep, job_repository: JobRepositoryDep, job_id: str) -> StreamingResponse:
    await asyncio.to_thread(get_series_generation_status, series_id, container, job_repository, job_id=job_id)
    async def events():
        while True:
            payload = await asyncio.to_thread(get_series_generation_status, series_id, container, job_repository, job_id=job_id)
            yield f"event: progress\ndata: {json.dumps(payload['snapshot'], ensure_ascii=False)}\n\n"
            if payload["snapshot"]["status"] in {"succeeded", "failed", "cancelled", "idle"}:
                return
            await asyncio.sleep(0.5)
    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})


@router.get("/api/series/{series_id}/generate/status")
def get_series_generation_status(series_id: str, container: WorkspaceServicesDep, job_repository: JobRepositoryDep, job_id: str | None = None) -> dict[str, object]:
    try:
        snapshot = durable_status(job_repository, workspace_id=container.workspace_id, resource_id=series_id,
            operations=("generate_series_batch",), batch=True, job_id=job_id)
    except LookupError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    return {"task_id": _build_series_task_id(series_id), "job_id": snapshot["job_id"], "snapshot": snapshot}


def _build_task_id(series_id: str, video_id: str) -> str:
    """构建单个视频的进度跟踪任务 ID。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。

    Returns:
        格式为 `{series_id}/{video_id}` 的任务 ID。
    """
    return f"{series_id}/{video_id}"


def _build_series_task_id(series_id: str) -> str:
    """构建系列级批量生成的进度跟踪任务 ID。

    Args:
        series_id: 系列 ID。

    Returns:
        格式为 `series/{series_id}` 的任务 ID。
    """
    return f"series/{series_id}"


def _build_mindmap_task_id(series_id: str, video_id: str) -> str:
    """构建单视频思维导图生成的进度跟踪任务 ID。

    Args:
        series_id: 系列 ID。
        video_id: 视频 ID。

    Returns:
        格式为 `mindmap|{series_id}|{video_id}` 的任务 ID。
    """
    return f"mindmap|{series_id}|{video_id}"


def _get_pending_series_videos(container, series_id: str) -> list[object]:
    """获取系列下所有未处理（processed=False）的视频列表。

    Args:
        container: API 容器。
        series_id: 系列 ID。

    Returns:
        未处理视频的列表。

    Raises:
        HTTPException(404): 系列不存在。
    """
    library = container.list_video_library.run()
    series = next((item for item in library.series if item.id == series_id), None)
    if series is None:
        raise HTTPException(status_code=404, detail=f"series not found '{series_id}'")
    return [video for video in series.videos if not video.processed]


def _ensure_video_exists(container, series_id: str, video_id: str):
    """确认视频资源存在；媒体动作由调用方额外要求可用源文件。

    Args:
        container: API 容器。
        series_id: 系列 ID。
        video_id: 视频 ID。

    Returns:
        视频的库卡片 DTO（标题、原文件名），导出时用来命名文件。

    Raises:
        HTTPException(404): 视频不存在。
    """
    library = container.list_video_library.run()
    series = next((item for item in library.series if item.id == series_id), None)
    video = next((item for item in series.videos if item.id == video_id), None) if series is not None else None
    if video is None:
        raise HTTPException(status_code=404, detail=f"未找到该视频，可能尚未下载：{series_id}/{video_id}")
    return video


def _ensure_source_media_available(source) -> None:
    """将断开的外部媒体引用转换为可读的 HTTP 错误。"""
    if not source.source_path.is_file():
        raise HTTPException(status_code=503, detail=f"source media unavailable: {source.source_path}")


def _require_video_source(container, series_id: str, video_id: str):
    _ensure_video_exists(container, series_id, video_id)
    source = container.get_video_source.run(series_id, video_id)
    if source is None:
        raise HTTPException(status_code=503, detail=f"source media unavailable: {series_id}/{video_id}")
    return source


def _html_response(html: str, filename: str) -> Response:
    """构造带 Content-Disposition 下载头的 HTML HTTP 响应。

    Args:
        html: 渲染后的 HTML 文本内容。
        filename: 下载文件名。

    Returns:
        Response（`text/html; charset=utf-8`）。
    """
    return Response(
        content=html,
        media_type="text/html; charset=utf-8",
        headers={"Content-Disposition": _content_disposition_attachment(filename)},
    )


def _markdown_response(markdown: str, filename: str) -> Response:
    """构造带 Content-Disposition 下载头的 Markdown HTTP 响应。

    Args:
        markdown: 渲染后的 Markdown 文本内容。
        filename: 下载文件名。

    Returns:
        Response（`text/markdown; charset=utf-8`）。
    """
    return Response(
        content=markdown,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": _content_disposition_attachment(filename)},
    )


def _zip_response(content: bytes, filename: str) -> Response:
    """构造带 Content-Disposition 下载头的 ZIP HTTP 响应。"""
    return Response(
        content=content,
        media_type="application/zip",
        headers={"Content-Disposition": _content_disposition_attachment(filename)},
    )


def _content_disposition_attachment(filename: str) -> str:
    """构建兼容 ASCII 和 UTF-8 的 Content-Disposition attachment 头。

    Args:
        filename: 原始文件名（可能含中文等非 ASCII 字符）。

    Returns:
        格式为 `attachment; filename="..."; filename*=UTF-8''...` 的头值。
    """
    suffix = Path(filename).suffix
    ascii_filename = filename.encode("ascii", errors="ignore").decode("ascii").strip(" .-_")
    if not any(char.isalnum() for char in Path(ascii_filename).stem):
        # 中文名去掉非 ASCII 后只剩符号；新浏览器读 filename*，这里只给旧客户端兜底。
        ascii_filename = f"export{suffix}"
    quoted_filename = ascii_filename.replace("\\", "\\\\").replace('"', r"\"")
    encoded_filename = quote(filename, safe="")
    return f'attachment; filename="{quoted_filename}"; filename*=UTF-8\'\'{encoded_filename}'


def _export_filename(video, export_label: str, suffix: str = ".md") -> str:
    """单个视频导出的文件名：`{标题}-{类型}{后缀}`，如 `4.8 子查询-转写稿.md`。"""
    return f"{video_title_stem(video.title, video.id)}-{export_label}{suffix}"


def _media_filename(video, suffix: str) -> str:
    """字幕和原视频的文件名：本地视频沿用原文件名，链接视频用标题。"""
    return f"{video_media_stem(video.title, video.source_name, video.id, is_linked=video.is_linked)}{suffix}"

