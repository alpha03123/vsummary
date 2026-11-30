"""单视频总结生成用例（生成层编排核心）。

按 `探测 → 抽音频 → 转写 → （可选）增强 → 落转写 → LLM 总结 → 提交`
的流水线把视频转换为结构化总结文档。中间产物全部在 staging 目录
下生成，最终通过原子 move 提交到 `output_dir`，保证失败时不会
污染既有制品。

进度上报：
- 阶段名（`stage`）：`probe` / `extract_audio` / `transcribe` /
  `enhance_transcript` / `summarize`；
- 转写阶段会按 0.0-1.0 的 ratio 把进度插值到 20%-75% 区间；
- 失败/取消会被翻译为 SSE 事件，由 `ProgressReporter` 实现方路由。

错误处理与重试：
- 不做自动重试；调用方如需重试应重新触发整个用例；
- LLM 阶段的异常会被包装为带中文错误信息的 `RuntimeError`，
  若底层是连接错误，会附带「请检查 Base URL」提示；
- 取消信号来自 `ProgressReporter.is_cancel_requested` 或外部
  传入的 `GenerationCancellationContext`，触发后会中断正在进行
  的 LLM 调用与子进程，staging 目录会被清理。
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from contextlib import suppress
import logging
import math
from pathlib import Path
import shutil
from uuid import uuid4

from backend.core.errors import TemporaryServiceError, UserVisibleError
from backend.video_summary.domain.models import ManualTranscriptInput, SummaryDocument, Transcript, TranscriptSegment, VideoAsset
from backend.video_summary.generation.cancellation import GenerationCancellationContext
from backend.video_summary.generation.renderers import render_markdown
from backend.video_summary.generation.ports import (
    FrameExtractor,
    GenerationArtifactStore,
    MediaProcessor,
    ManualTranscriptSource,
    NoTranscribableAudioError,
    NoVideoFramesError,
    ProgressReporter,
    SavedTranscriptSource,
    SubtitleTranscriptSource,
    Summarizer,
    TranscriptEnhancer,
    Transcriber,
    VisualSummaryEnricher,
)
from backend.video_summary.generation.stage_cache import GenerationStageCache
from backend.video_summary.generation.visuals import ExtractedChapterFrame, PlannedChapterFrame


LOGGER = logging.getLogger(__name__)

PROCESSING_MODES = {"summary", "transcript"}


class GenerateCancelledError(RuntimeError):
    """生成任务被用户取消时抛出的业务异常。"""


class GenerateVideoSummary:
    """单视频总结生成用例（生成层核心编排）。

    编排流水线（任一阶段被取消都会立刻中断后续步骤）：
    1. `probe_duration` 获取视频时长；
    2. `extract_audio` 从视频抽取音频（按媒体实现身份做缓存复用）；
    3. `transcribe` 转写音频为 `Transcript`（按转写实现身份做缓存复用）；
    4. 可选 `enhance` 用 LLM 修正 ASR 噪声（按增强实现身份做缓存复用）；
    5. 落盘「增强后转写」「清洗后转写」；
    6. `summarize` 调用 LLM 生成 `SummaryDocument`；
    7. 落盘总结文档，并把 staging 目录原子提交到 `output_dir`。

    持久化 vs 临时：
    - 持久化：`output_dir` 下的制品（仅在第 7 步原子提交后可见）；
    - 临时：`staging_dir` 下的中间文件（任一阶段失败/取消都会被清理）；
    - 缓存：由调用方指定独立目录；直接运行时默认 `output_dir/.cache`。
    """

    def __init__(
        self,
        media_processor: MediaProcessor,
        transcriber: Transcriber,
        transcript_enhancer: TranscriptEnhancer | None,
        summarizer: Summarizer,
        artifact_store: GenerationArtifactStore,
        subtitle_provider: SubtitleTranscriptSource | None = None,
        manual_transcript_provider: ManualTranscriptSource | None = None,
        saved_transcript_provider: SavedTranscriptSource | None = None,
        frame_extractor: FrameExtractor | None = None,
        chapter_screenshots_enabled: bool = True,
        visual_summary_enricher: VisualSummaryEnricher | None = None,
        multimodal_visual_enabled: bool = False,
        max_visual_frames: int = 6,
        ai_summary_runner: Callable[..., Awaitable[None]] | None = None,
    ) -> None:
        """注入媒体处理、转写、（可选）转写增强、总结与制品落盘端口。

        Args:
            media_processor: 用于探测时长与抽取音频的端口。
            transcriber: 同步转写端口（实现内自行管理线程）。
            transcript_enhancer: 可选的转写增强端口；为 `None` 时跳过
                「AI 修正」阶段。
            summarizer: LLM 总结端口。
            artifact_store: 制品落盘端口。
        """
        self._media_processor = media_processor
        self._transcriber = transcriber
        self._transcript_enhancer = transcript_enhancer
        self._summarizer = summarizer
        self._artifact_store = artifact_store
        self._subtitle_provider = subtitle_provider
        self._manual_transcript_provider = manual_transcript_provider
        self._saved_transcript_provider = saved_transcript_provider
        self._frame_extractor = frame_extractor
        self._chapter_screenshots_enabled = chapter_screenshots_enabled
        self._visual_summary_enricher = visual_summary_enricher
        self._multimodal_visual_enabled = multimodal_visual_enabled
        self._max_visual_frames = max_visual_frames
        self._ai_summary_runner = ai_summary_runner
        self._ai_summary_tasks: set[asyncio.Task[None]] = set()
        if self._multimodal_visual_enabled and not self._chapter_screenshots_enabled:
            raise ValueError("启用多模态视觉增强前必须先启用章节截图。")
        if self._max_visual_frames <= 0:
            raise ValueError("max_visual_frames 必须是正整数。")

    async def run(
        self,
        video_path: Path,
        output_dir: Path,
        progress_reporter: ProgressReporter | None = None,
        cancellation: GenerationCancellationContext | None = None,
        manual_transcript: ManualTranscriptInput | None = None,
        use_saved_manual_transcript: bool = True,
        processing_mode: str = "summary",
        ai_summary_template: str = "general",
        on_ai_summary_completed: Callable[[], None] | None = None,
        source_url: str = "",
        cache_dir: Path | None = None,
        title: str = "",
    ) -> SummaryDocument | None:
        """为指定视频生成结构化总结文档。

        Args:
            video_path: 视频源文件路径。
            output_dir: 制品最终写入目录。
            cache_dir: 可跨任务复用的阶段缓存目录，与每次任务的临时产物分开。
            progress_reporter: 可选进度上报端口；为 `None` 时不进行 SSE 上报。
            cancellation: 可选的外部取消上下文；为 `None` 且提供了
                `progress_reporter` 时会自动创建一个，并把 reporter 的
                `is_cancel_requested` 镜像到内部 `GenerationCancellationContext`。

        Returns:
            最终生成的结构化 `SummaryDocument`。

        Raises:
            GenerateCancelledError: 用户取消生成时抛出。
            RuntimeError: LLM 阶段异常会被包装为带中文提示的 `RuntimeError`。
            LookupError: 底层端口抛出的「无制品」错误。
        """
        if processing_mode not in PROCESSING_MODES:
            raise ValueError(f"unsupported processing mode: {processing_mode}")
        resolved_cancellation = cancellation
        cancel_watch_task: asyncio.Task[None] | None = None
        if resolved_cancellation is None and progress_reporter is not None:
            resolved_cancellation = GenerationCancellationContext(str(output_dir))
            cancel_watch_task = asyncio.create_task(
                _mirror_progress_cancellation(progress_reporter, resolved_cancellation)
            )

        try:
            return await self._run_with_cancellation(
                video_path=video_path,
                output_dir=output_dir,
                progress_reporter=progress_reporter,
                cancellation=resolved_cancellation,
                manual_transcript=manual_transcript,
                use_saved_manual_transcript=use_saved_manual_transcript,
                processing_mode=processing_mode,
                ai_summary_template=ai_summary_template,
                on_ai_summary_completed=on_ai_summary_completed,
                source_url=source_url,
                cache_dir=cache_dir if cache_dir is not None else output_dir / ".cache",
                title=title,
            )
        except (asyncio.CancelledError, GenerateCancelledError):
            if resolved_cancellation is not None:
                resolved_cancellation.request_cancel()
            raise
        finally:
            if cancel_watch_task is not None:
                cancel_watch_task.cancel()
                with suppress(asyncio.CancelledError):
                    await cancel_watch_task

    async def _run_with_cancellation(
        self,
        *,
        video_path: Path,
        output_dir: Path,
        progress_reporter: ProgressReporter | None,
        cancellation: GenerationCancellationContext | None,
        manual_transcript: ManualTranscriptInput | None,
        use_saved_manual_transcript: bool,
        processing_mode: str,
        ai_summary_template: str,
        on_ai_summary_completed: Callable[[], None] | None,
        source_url: str,
        cache_dir: Path,
        title: str,
    ) -> SummaryDocument | None:
        """前置取消检查 → 准备 staging 目录 → 跑核心流水线 → 清理 staging。

        任何阶段失败/取消都会通过 `finally` 清理 staging 目录，
        确保既有 `output_dir` 不会被污染。若 staging 目录在流水线中被
        异常删除，则只重试一次，并复用已完成的阶段缓存。
        """
        _raise_if_cancelled(progress_reporter, cancellation)
        await asyncio.to_thread(output_dir.mkdir, parents=True, exist_ok=True)
        for attempt in range(2):
            staging_dir = output_dir.parent / f".{output_dir.name}.generation-{uuid4().hex}.tmp"
            await asyncio.to_thread(staging_dir.mkdir, parents=True, exist_ok=False)
            try:
                return await self._run_to_staging(
                    video_path=video_path,
                    output_dir=output_dir,
                    staging_dir=staging_dir,
                    progress_reporter=progress_reporter,
                    cancellation=cancellation,
                    manual_transcript=manual_transcript,
                    use_saved_manual_transcript=use_saved_manual_transcript,
                    processing_mode=processing_mode,
                    ai_summary_template=ai_summary_template,
                    on_ai_summary_completed=on_ai_summary_completed,
                    source_url=source_url,
                    cache_dir=cache_dir,
                    title=title,
                )
            except FileNotFoundError:
                if attempt == 0 and not staging_dir.exists():
                    continue
                raise
            finally:
                await asyncio.to_thread(_remove_tree_if_exists, staging_dir)

    async def _run_to_staging(
        self,
        *,
        video_path: Path,
        output_dir: Path,
        staging_dir: Path,
        progress_reporter: ProgressReporter | None,
        cancellation: GenerationCancellationContext | None,
        manual_transcript: ManualTranscriptInput | None,
        use_saved_manual_transcript: bool,
        processing_mode: str,
        ai_summary_template: str,
        on_ai_summary_completed: Callable[[], None] | None,
        source_url: str,
        cache_dir: Path,
        title: str,
    ) -> SummaryDocument | None:
        """在 staging 目录下依次跑各生成阶段，全部成功后原子提交到 `output_dir`。

        每个阶段都会：
        1. 视情况推进 `progress_reporter`；
        2. 优先尝试从 `GenerationStageCache` 复用上一次的中间产物；
        3. 在阻塞调用之前检查取消信号，避免浪费昂贵的计算。
        """
        stage_cache = GenerationStageCache(cache_dir, video_path)
        # Cloud stores every media blob as "source.<ext>", so the file stem is not a title.
        video_title = title.strip() or video_path.stem
        resolved_manual_transcript = manual_transcript
        if resolved_manual_transcript is None and use_saved_manual_transcript and self._manual_transcript_provider is not None:
            resolved_manual_transcript = await asyncio.to_thread(
                self._manual_transcript_provider.load,
                output_dir,
            )

        saved_transcript = None
        if (
            processing_mode == "summary"
            and resolved_manual_transcript is None
            and use_saved_manual_transcript
            and self._saved_transcript_provider is not None
        ):
            saved_transcript = await asyncio.to_thread(self._saved_transcript_provider.load, output_dir)

        subtitle_transcript = None
        if resolved_manual_transcript is not None:
            transcript = resolved_manual_transcript.transcript
            video = VideoAsset(
                source_path=video_path,
                title=video_title,
                duration_seconds=max(segment.end_seconds for segment in transcript.segments),
            )
            transcript_source_identity = "manual-srt-v1"
            if progress_reporter is not None:
                progress_reporter.update("load_manual_srt", 20.0, "正在使用你提供的字幕，无需重新识别讲话")
        elif saved_transcript is not None:
            transcript = saved_transcript
            video = VideoAsset(
                source_path=video_path,
                title=video_title,
                duration_seconds=max(segment.end_seconds for segment in transcript.segments),
            )
            transcript_source_identity = "saved-transcript-v1"
            if progress_reporter is not None:
                progress_reporter.update("load_transcript", 80.0, "正在使用已有文字，无需重新识别讲话")
        elif self._subtitle_provider is not None:
            if progress_reporter is not None:
                progress_reporter.update("probe_subtitles", 5.0, "正在检查视频是否自带可用字幕")
            try:
                subtitle_identity = f"{_cache_identity(self._subtitle_provider)}|source={source_url}"
                subtitle_transcript = await asyncio.to_thread(stage_cache.load_transcript, "subtitles", identity=subtitle_identity)
                if subtitle_transcript is None:
                    subtitle_transcript = await asyncio.to_thread(
                        self._subtitle_provider.load, video_path, staging_dir, cancellation, source_url=source_url,
                    )
                    _raise_if_cancelled(progress_reporter, cancellation)
                    if subtitle_transcript is not None:
                        await asyncio.to_thread(stage_cache.store_transcript, "subtitles", subtitle_transcript, identity=subtitle_identity)
            except InterruptedError as error:
                raise GenerateCancelledError(str(error) or "生成已取消") from error
            _raise_if_cancelled(progress_reporter, cancellation)

        if resolved_manual_transcript is None and saved_transcript is None and subtitle_transcript is not None:
            video = VideoAsset(
                source_path=video_path,
                title=video_title,
                duration_seconds=max(segment.end_seconds for segment in subtitle_transcript.segments),
            )
            transcript = subtitle_transcript
            transcript_source_identity = f"subtitle:{subtitle_identity}"
            if progress_reporter is not None:
                progress_reporter.update("extract_subtitles", 20.0, "已找到视频字幕，无需重新识别讲话")
        elif resolved_manual_transcript is None and saved_transcript is None:
            audio_path = staging_dir / "audio.wav"
            transcript_stem = staging_dir / "transcript"
            media_identity = _cache_identity(self._media_processor)
            transcriber_identity = _cache_identity(self._transcriber)
            transcript_source_identity = f"whisper:{transcriber_identity}"
            if progress_reporter is not None:
                progress_reporter.update("probe", 5.0, "正在读取视频信息")
            video = VideoAsset(
                source_path=video_path,
                title=video_title,
                duration_seconds=await asyncio.to_thread(self._media_processor.probe_duration, video_path),
            )
            _raise_if_cancelled(progress_reporter, cancellation)

            transcript = await asyncio.to_thread(stage_cache.load_transcript, "whisper", identity=transcriber_identity)
            if transcript is not None:
                if progress_reporter is not None:
                    progress_reporter.update("load_transcript", 75.0, "正在使用缓存的转写，无需重新识别讲话")
            else:
                if progress_reporter is not None:
                    progress_reporter.update("extract_audio", 15.0, "正在读取视频中的声音")
                try:
                    audio_restored = await asyncio.to_thread(stage_cache.restore_audio, audio_path, identity=media_identity)
                    if not audio_restored:
                        await asyncio.to_thread(self._media_processor.extract_audio, video_path, audio_path, cancellation)
                        _raise_if_cancelled(progress_reporter, cancellation)
                        await asyncio.to_thread(stage_cache.store_audio, audio_path, identity=media_identity)
                except NoTranscribableAudioError:
                    # Failing (instead of publishing a placeholder) leaves nothing published, so the
                    # job is not charged.
                    raise UserVisibleError("no_speech", NO_AUDIO_MESSAGE) from None
                else:
                    _raise_if_cancelled(progress_reporter, cancellation)

                    if progress_reporter is not None:
                        progress_reporter.update("transcribe", 20.0, "正在识别视频中的讲话，转换为文字")
                    transcript = await asyncio.to_thread(
                        self._transcriber.transcribe,
                        audio_path,
                        transcript_stem,
                        None
                        if progress_reporter is None
                        else lambda ratio: _handle_transcribe_progress(progress_reporter, ratio),
                    )
                    _raise_if_cancelled(progress_reporter, cancellation)
                    await asyncio.to_thread(
                        stage_cache.store_transcript,
                        "whisper",
                        transcript,
                        identity=transcriber_identity,
                    )
            _raise_if_cancelled(progress_reporter, cancellation)
            _require_speech(transcript, video.duration_seconds)

        enhancer_identity = (
            f"{_cache_identity(self._transcript_enhancer)}|source={transcript_source_identity}"
            if self._transcript_enhancer is not None
            else ""
        )
        if (
            self._transcript_enhancer is not None
            and resolved_manual_transcript is None
            and saved_transcript is None
        ):
            if progress_reporter is not None:
                progress_reporter.update("enhance_transcript", 78.0, "正在修正文字中的错字和断句")
            _raise_if_cancelled(progress_reporter, cancellation)
            enhanced_transcript = await asyncio.to_thread(
                stage_cache.load_transcript,
                "transcript-enhance",
                identity=enhancer_identity,
            )
            if enhanced_transcript is None:
                try:
                    enhanced_transcript = await self._transcript_enhancer.enhance(video, transcript, cancellation)
                except GenerateCancelledError:
                    raise
                except Exception as error:
                    raise _llm_stage_failure("文字校对", error) from error
                _raise_if_cancelled(progress_reporter, cancellation)
                await asyncio.to_thread(
                    stage_cache.store_transcript,
                    "transcript-enhance",
                    enhanced_transcript,
                    identity=enhancer_identity,
                )
            transcript = enhanced_transcript
            _raise_if_cancelled(progress_reporter, cancellation)
            await self._artifact_store.save_enhanced_transcript(
                transcript=transcript,
                output_dir=staging_dir,
            )
            _raise_if_cancelled(progress_reporter, cancellation)

        if resolved_manual_transcript is not None:
            await self._artifact_store.save_manual_transcript(
                manual_transcript=resolved_manual_transcript,
                output_dir=staging_dir,
            )
            _raise_if_cancelled(progress_reporter, cancellation)

        await self._artifact_store.save_cleaned_transcript(
            video=video,
            transcript=transcript,
            output_dir=staging_dir,
        )
        _raise_if_cancelled(progress_reporter, cancellation)

        ai_summary_task: asyncio.Task[None] | None = None
        def report_ai_summary_progress(stage: str, detail: str) -> None:
            _raise_if_cancelled(progress_reporter, cancellation)
            if progress_reporter is not None:
                progress_reporter.update(stage, None, detail)

        # B（唯一 AI 概括）只依赖转写和原视频。它与 A 并发执行，但主任务
        # 必须在发布完成前等待它，避免 SQL 层把「只有逐字稿」误报为完整生成。
        if processing_mode == "summary" and self._ai_summary_runner is not None:
            ai_summary_task = self._start_ai_summary_task(
                video=video,
                transcript=transcript,
                output_dir=output_dir,
                on_completed=on_ai_summary_completed,
                on_progress=report_ai_summary_progress,
                cache_dir=cache_dir,
                template=ai_summary_template,
                cancellation=cancellation,
            )

        if processing_mode == "transcript":
            if progress_reporter is not None:
                progress_reporter.update("publish", 99.0, "正在保存识别出的文字")
            await asyncio.to_thread(
                _commit_transcript_artifacts,
                staging_dir,
                output_dir,
                remove_manual_source=not use_saved_manual_transcript,
            )
            return None

        if progress_reporter is not None:
            progress_reporter.update("summarize", 88.0, "正在整理内容、划分章节和提炼要点")
        _raise_if_cancelled(progress_reporter, cancellation)
        try:
            summary_document = await self._summarizer.summarize(video, transcript, cancellation)
        except GenerateCancelledError:
            raise
        except Exception as error:
            raise _llm_stage_failure("AI 总结", error) from error
        _raise_if_cancelled(progress_reporter, cancellation)
        extracted_frames: list[ExtractedChapterFrame] = []
        if self._chapter_screenshots_enabled:
            summary_document, extracted_frames = await _attach_chapter_screenshots(
                summary_document,
                video=video,
                staging_dir=staging_dir,
                frame_extractor=self._frame_extractor,
                progress_reporter=progress_reporter,
                cancellation=cancellation,
                max_visual_frames=self._max_visual_frames,
            )
        visual_frames = _select_visual_analysis_frames(extracted_frames, self._max_visual_frames)
        if self._multimodal_visual_enabled and visual_frames:
            if self._visual_summary_enricher is None:
                raise RuntimeError("多模态视觉增强未配置模型适配器。")
            if progress_reporter is not None:
                progress_reporter.update("enrich_visual_summary", 98.0, "正在结合画面完善概况")
            _raise_if_cancelled(progress_reporter, cancellation)
            try:
                summary_document, visual_evidence = await self._visual_summary_enricher.enrich(
                    video=video,
                    transcript=transcript,
                    draft=summary_document,
                    frames=visual_frames,
                    cancellation=cancellation,
                )
                summary_document = _restore_display_frame_references(summary_document, extracted_frames)
            except GenerateCancelledError:
                raise
            except Exception:
                LOGGER.exception("多模态视觉增强失败，保留文本概况和章节截图")
                if progress_reporter is not None:
                    progress_reporter.update("enrich_visual_summary", 99.0, "文本概况已生成；本次未能读取画面")
            else:
                _raise_if_cancelled(progress_reporter, cancellation)
                await self._artifact_store.save_visual_evidence(evidence=visual_evidence, output_dir=staging_dir)
        if ai_summary_task is not None:
            if progress_reporter is not None:
                progress_reporter.update("finalize_ai_summary", 98.0, "文字整理已完成，正在等待 AI 概况生成")
            await ai_summary_task
        await self._artifact_store.save_summary_document(document=summary_document, output_dir=staging_dir)
        _raise_if_cancelled(progress_reporter, cancellation)
        if progress_reporter is not None:
            progress_reporter.update("publish", 99.0, "正在保存生成结果")
        await asyncio.to_thread(
            _commit_generation_artifacts,
            staging_dir,
            output_dir,
            remove_manual_source=not use_saved_manual_transcript,
        )
        return summary_document

    def _start_ai_summary_task(
        self,
        *,
        video: VideoAsset,
        transcript: Transcript,
        output_dir: Path,
        on_completed: Callable[[], None] | None,
        on_progress: Callable[[str, str], None] | None,
        cache_dir: Path,
        template: str,
        cancellation: GenerationCancellationContext | None,
    ) -> asyncio.Task[None]:
        from backend.video_summary.generation.cancellation import cancellable_await
        import inspect

        kwargs: dict[str, object] = {
            "video": video,
            "transcript": transcript,
            "output_dir": output_dir,
            "on_progress": on_progress,
            "cache_dir": cache_dir,
            "template": template,
        }
        if cancellation is not None:
            try:
                params = inspect.signature(self._ai_summary_runner).parameters
            except (TypeError, ValueError):
                params = {}
            if "cancellation" in params or any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()):
                kwargs["cancellation"] = cancellation
        request = self._ai_summary_runner(**kwargs)
        task = asyncio.create_task(cancellable_await(request, cancellation) if cancellation else request)
        self._ai_summary_tasks.add(task)

        def _record_completion(completed: asyncio.Task[None]) -> None:
            self._ai_summary_tasks.discard(completed)
            if completed.cancelled():
                LOGGER.info("并发 AI 概括任务已取消", extra={"event": "ai_summary_cancelled"})
                return
            error = completed.exception()
            if error is not None:
                LOGGER.error(
                    "并发 AI 概括生成失败",
                    exc_info=(type(error), error, error.__traceback__),
                )
                return
            if on_completed is not None:
                try:
                    on_completed()
                except Exception:
                    LOGGER.exception("并发 AI 概括完成后的索引刷新排队失败")

        task.add_done_callback(_record_completion)
        return task


async def _attach_chapter_screenshots(
    document: SummaryDocument,
    *,
    video: VideoAsset,
    staging_dir: Path,
    frame_extractor: FrameExtractor | None,
    progress_reporter: ProgressReporter | None,
    cancellation: GenerationCancellationContext | None,
    max_visual_frames: int,
) -> tuple[SummaryDocument, list[ExtractedChapterFrame]]:
    """按模型规划时间点抽取章节截图；音频媒体不产生视觉制品。"""
    chapters = document.summary_data.get("chapters")
    if frame_extractor is None or not isinstance(chapters, list) or not chapters:
        return document, []

    summary_data = dict(document.summary_data)
    try:
        plans = validate_visual_frame_plan(document=document, video=video, max_visual_frames=max_visual_frames)
    except ValueError as error:
        LOGGER.warning(
            "章节截图计划无效，跳过截图但继续发布文本制品：%s",
            error,
            extra={"event": "chapter_screenshot_plan_skipped"},
        )
        return document, []
    plan_by_chapter_id = {plan.chapter_id: plan for plan in plans}
    enriched_chapters: list[object] = []
    extracted_frames: list[ExtractedChapterFrame] = []
    screenshot_dir = staging_dir / "screenshots"
    for index, raw_chapter in enumerate(chapters, start=1):
        if not isinstance(raw_chapter, dict):
            enriched_chapters.append(raw_chapter)
            continue
        plan = plan_by_chapter_id.get(str(raw_chapter.get("id", "")).strip())
        if plan is None:
            enriched_chapters.append(raw_chapter)
            continue
        if progress_reporter is not None:
            progress_reporter.update(
                "extract_screenshots",
                92.0 + len(extracted_frames) * 6.0 / max(1, len(plans)),
                f"正在生成章节插图 {len(extracted_frames) + 1}/{len(plans)}",
            )
        _raise_if_cancelled(progress_reporter, cancellation)
        try:
            await asyncio.to_thread(
                frame_extractor.extract_frame,
                video.source_path,
                plan.timestamp_seconds,
                screenshot_dir / plan.image_filename,
                cancellation,
            )
        except InterruptedError as error:
            raise GenerateCancelledError(str(error) or "生成已取消") from error
        except NoVideoFramesError:
            LOGGER.info(
                "媒体不含视频流，跳过章节截图",
                extra={"event": "chapter_screenshot_skipped_no_video_stream"},
            )
            enriched_chapters.append(raw_chapter)
            enriched_chapters.extend(chapters[index:])
            summary_data["chapters"] = enriched_chapters
            return SummaryDocument(
                markdown=render_markdown(summary_data),
                summary_data=summary_data,
                mindmap_data=document.mindmap_data,
            ), []
        except Exception:
            LOGGER.exception("章节截图生成失败", extra={"chapter_id": plan.chapter_id})
            enriched_chapters.append(raw_chapter)
            continue
        _raise_if_cancelled(progress_reporter, cancellation)
        enriched_chapters.append({**raw_chapter, "image_filename": plan.image_filename})
        extracted_frames.append(
            ExtractedChapterFrame(
                chapter_id=plan.chapter_id,
                timestamp_seconds=plan.timestamp_seconds,
                image_filename=plan.image_filename,
                path=screenshot_dir / plan.image_filename,
            )
        )

    summary_data["chapters"] = enriched_chapters
    return SummaryDocument(
        markdown=render_markdown(summary_data),
        summary_data=summary_data,
        mindmap_data=document.mindmap_data,
    ), extracted_frames


def validate_visual_frame_plan(
    *,
    document: SummaryDocument,
    video: VideoAsset,
    max_visual_frames: int,
) -> list[PlannedChapterFrame]:
    """验证每章一张的截图计划；读图配额不在此处裁剪。"""
    if max_visual_frames <= 0:
        raise ValueError("max_visual_frames 必须是正整数。")
    chapters = document.summary_data.get("chapters")
    if not isinstance(chapters, list):
        raise ValueError("总结章节数据无效。")
    plans: list[PlannedChapterFrame] = []
    seen_ids: set[str] = set()
    for index, chapter in enumerate(chapters, start=1):
        if not isinstance(chapter, dict):
            raise ValueError(f"第 {index} 章数据不是对象。")
        chapter_id = str(chapter.get("id", "")).strip()
        if not chapter_id or chapter_id in seen_ids:
            raise ValueError(f"第 {index} 章 ID 无效或重复。")
        seen_ids.add(chapter_id)
        timestamp = chapter.get("image_timestamp_seconds")
        if timestamp is None:
            raise ValueError(f"第 {index} 章缺少章节截图时间点。")
        start = chapter.get("start_seconds")
        end = chapter.get("end_seconds")
        if not all(isinstance(value, int | float) and math.isfinite(value) for value in (timestamp, start, end)):
            raise ValueError(f"第 {index} 章截图时间范围无效。")
        if end < start or timestamp < start or timestamp > end or timestamp < 0 or timestamp > video.duration_seconds:
            raise ValueError(f"第 {index} 章截图时间点不在有效范围内。")
        plans.append(
            PlannedChapterFrame(
                chapter_id=chapter_id,
                timestamp_seconds=float(timestamp),
                image_filename=f"chapter-{index:02d}.jpg",
            )
        )
    if len(plans) != len(chapters):
        raise ValueError("每个章节都必须提供一个截图时间点。")
    return plans


def _select_visual_analysis_frames(
    frames: list[ExtractedChapterFrame],
    max_visual_frames: int,
) -> list[ExtractedChapterFrame]:
    """从每章展示帧中确定性选出受视觉 token 配额限制的读图子集。"""
    if len(frames) <= max_visual_frames:
        return frames
    if max_visual_frames <= 0:
        raise ValueError("max_visual_frames 必须是正整数。")
    if max_visual_frames == 1:
        return [frames[0]]
    last_index = len(frames) - 1
    indexes = {
        round(position * last_index / (max_visual_frames - 1))
        for position in range(max_visual_frames)
    }
    return [frame for index, frame in enumerate(frames) if index in indexes]


def _restore_display_frame_references(
    document: SummaryDocument,
    frames: list[ExtractedChapterFrame],
) -> SummaryDocument:
    """视觉增强只读取子集时，仍由系统恢复所有章节的展示帧绑定。"""
    frames_by_chapter = {frame.chapter_id: frame for frame in frames}
    chapters = document.summary_data.get("chapters")
    if not isinstance(chapters, list):
        raise ValueError("多模态总结缺少章节数据。")
    summary_data = dict(document.summary_data)
    restored_chapters: list[object] = []
    for chapter in chapters:
        if not isinstance(chapter, dict):
            raise ValueError("多模态总结章节格式无效。")
        restored = dict(chapter)
        restored.pop("image_timestamp_seconds", None)
        restored.pop("image_filename", None)
        frame = frames_by_chapter.get(str(chapter.get("id", "")))
        if frame is not None:
            restored["image_timestamp_seconds"] = frame.timestamp_seconds
            restored["image_filename"] = frame.image_filename
        restored_chapters.append(restored)
    summary_data["chapters"] = restored_chapters
    return SummaryDocument(
        markdown=render_markdown(summary_data),
        summary_data=summary_data,
        mindmap_data=document.mindmap_data,
    )


NO_AUDIO_MESSAGE = "视频无声音且无字幕，暂不支持处理。"
NO_SPEECH_MESSAGE = "未识别到视频中的人声（如纯音乐、无配音视频），暂不支持处理。"
# Placeholders transcribers return when they hear nothing (Bailian: SUCCESS_WITH_NO_VALID_FRAGMENT).
_NO_SPEECH_PLACEHOLDERS = {"无明显人声"}
_MIN_SPEECH_CHARS_PER_MINUTE = 10


def _require_speech(transcript: Transcript, duration_seconds: float) -> None:
    """Reject ASR output with almost no speech before anything is generated or published.

    A job that fails before publishing is not charged, so music-only or silent videos cost the
    user nothing; only the ASR call itself was spent.
    """
    characters = sum(len(segment.text.strip()) for segment in transcript.segments
        if segment.text.strip() not in _NO_SPEECH_PLACEHOLDERS)
    if characters < max(1.0, _MIN_SPEECH_CHARS_PER_MINUTE * duration_seconds / 60):
        raise UserVisibleError("no_speech", NO_SPEECH_MESSAGE)


LLM_UNAVAILABLE_MESSAGE = "AI 服务暂时无法连接，请稍后重试。"


def _llm_stage_failure(stage_label: str, error: Exception) -> UserVisibleError:
    """把 LLM 阶段的异常转成用户能看懂的失败；技术细节留在异常链和日志里。

    连不上模型服务属于临时故障，任务会被 worker 自动重试；其他失败（如多轮
    结构化校验仍不通过）提示用户重新生成。
    """
    if _contains_connection_failure(error):
        return TemporaryServiceError("llm_unavailable", LLM_UNAVAILABLE_MESSAGE)
    return UserVisibleError("ai_generation_failed", f"{stage_label}失败。")


def _cache_identity(component: object) -> str:
    """推导组件的「缓存身份」字符串，用于 stage_cache manifest。

    优先使用组件显式声明的 `cache_identity` 属性；否则退化为组件
    类型的 `module.qualname`，确保不同实现实例的身份稳定可比较。

    Args:
        component: 待推导的端口实现实例。

    Returns:
        缓存身份字符串；始终为非空。
    """
    explicit_identity = getattr(component, "cache_identity", None)
    if isinstance(explicit_identity, str) and explicit_identity.strip():
        return explicit_identity.strip()
    component_type = type(component)
    return f"{component_type.__module__}.{component_type.__qualname__}"


def _contains_connection_failure(error: BaseException) -> bool:
    """判断异常链路里是否包含连接失败的迹象。

    沿 `__cause__` / `__context__` 链遍历所有异常，对每个异常的
    `str(...)` 做小写匹配，命中任一连接失败关键字即返回 `True`。

    Args:
        error: 起始异常对象。

    Returns:
        若链路里存在连接失败迹象则为 `True`。
    """
    seen: set[int] = set()
    current: BaseException | None = error
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        message = str(current).lower()
        if (
            "connection refused" in message
            or "connect call failed" in message
            or "cannot connect to host" in message
            or "connection error" in message
            or "all connection attempts failed" in message
        ):
            return True
        if type(current).__name__ in _TEMPORARY_LLM_ERROR_TYPES:
            return True
        if getattr(current, "status_code", None) in {429, 500, 502, 503, 504}:
            return True
        if isinstance(current, (ConnectionError, TimeoutError)):
            return True
        current = current.__cause__ or current.__context__
    return False


# LiteLLM / httpx 的临时性故障类型（按类名匹配，生成层不直接依赖这些库）。
_TEMPORARY_LLM_ERROR_TYPES = frozenset({
    "APIConnectionError", "Timeout", "ServiceUnavailableError", "InternalServerError", "RateLimitError",
    "ConnectError", "ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout", "RemoteProtocolError",
})


def _handle_transcribe_progress(progress_reporter: ProgressReporter, ratio: float) -> None:
    """把转写器的内部 0.0-1.0 进度比换算成对外的 20%-75% 区间。

    先做一次取消检查，再以 `20.0 + ratio * 55.0` 的线性映射推进进度。

    Args:
        progress_reporter: 进度上报端口。
        ratio: 转写器内部进度（0.0-1.0）；会被夹紧后参与换算。
    """
    _raise_if_cancelled(progress_reporter)
    progress_reporter.update(
        "transcribe",
        20.0 + max(0.0, min(1.0, ratio)) * 55.0,
        "正在识别视频中的讲话，转换为文字",
    )


async def _mirror_progress_cancellation(
    progress_reporter: ProgressReporter,
    cancellation: GenerationCancellationContext,
) -> None:
    """把 `progress_reporter` 的取消信号镜像到 `cancellation` 上下文。

    每 50ms 轮询一次 reporter；一旦 reporter 报告取消，立即调用
    `cancellation.request_cancel()` 并退出协程。
    """
    while not cancellation.cancel_requested:
        if progress_reporter.is_cancel_requested():
            cancellation.request_cancel()
            return
        await asyncio.sleep(0.05)


def _raise_if_cancelled(
    progress_reporter: ProgressReporter | None,
    cancellation: GenerationCancellationContext | None = None,
) -> None:
    """若 reporter 已收到取消信号，则抛 `GenerateCancelledError`。

    Args:
        progress_reporter: 可选进度上报端口；为 `None` 时直接返回。

    Raises:
        GenerateCancelledError: reporter 处于取消态时抛出。
    """
    if cancellation is not None and cancellation.cancel_requested:
        raise GenerateCancelledError("生成已取消")
    if progress_reporter is None:
        return
    try:
        progress_reporter.raise_if_cancelled()
    except RuntimeError as error:
        raise GenerateCancelledError(str(error) or "生成已取消") from error


def _commit_generation_artifacts(
    staging_dir: Path,
    output_dir: Path,
    *,
    remove_manual_source: bool = False,
) -> None:
    """把 staging 目录里的全部产物原子提交到 `output_dir`。

    目录条目使用 `shutil.move` 整体替换（先 `rmtree` 旧目录），文件
    条目使用 `Path.replace` 原子改名。整个提交过程是同步执行的。

    Args:
        staging_dir: 临时 staging 目录（提交完成后调用方负责清理）。
        output_dir: 最终制品目录。
    """
    output_dir.mkdir(parents=True, exist_ok=True)
    staged_names = {source.name for source in staging_dir.iterdir()}
    for source in staging_dir.iterdir():
        target = output_dir / source.name
        if source.is_dir():
            if target.exists():
                shutil.rmtree(target)
            shutil.move(str(source), str(target))
            continue
        source.replace(target)
    for artifact_name in ("transcript.enhanced.json", "mindmap.json", "knowledge_cards.json", "visual.evidence.json"):
        if artifact_name not in staged_names:
            (output_dir / artifact_name).unlink(missing_ok=True)
    if "screenshots" not in staged_names:
        _remove_tree_if_exists(output_dir / "screenshots")
    (output_dir.parent / "mindmap.json").unlink(missing_ok=True)
    if remove_manual_source:
        (output_dir / "transcript.manual.srt").unlink(missing_ok=True)
        (output_dir / "transcript.source.json").unlink(missing_ok=True)


def _commit_transcript_artifacts(
    staging_dir: Path,
    output_dir: Path,
    *,
    remove_manual_source: bool = False,
) -> None:
    """提交转写制品，并移除所有依赖旧转写的派生制品。"""
    output_dir.mkdir(parents=True, exist_ok=True)
    transcript_artifacts = (
        "transcript.cleaned.json",
        "transcript.enhanced.json",
        "transcript.manual.srt",
        "transcript.source.json",
    )
    for artifact_name in transcript_artifacts:
        source = staging_dir / artifact_name
        target = output_dir / artifact_name
        if source.is_file():
            source.replace(target)
        elif artifact_name == "transcript.enhanced.json":
            target.unlink(missing_ok=True)
    if remove_manual_source:
        (output_dir / "transcript.manual.srt").unlink(missing_ok=True)
        (output_dir / "transcript.source.json").unlink(missing_ok=True)
    for artifact_name in ("summary.json", "summary.md", "mindmap.json", "knowledge_cards.json", "visual.evidence.json"):
        (output_dir / artifact_name).unlink(missing_ok=True)
    _remove_tree_if_exists(output_dir / "screenshots")
    (output_dir.parent / "mindmap.json").unlink(missing_ok=True)


def _remove_tree_if_exists(path: Path) -> None:
    """目录存在时 `shutil.rmtree` 递归删除；不存在时静默忽略。"""
    if path.exists():
        shutil.rmtree(path)
