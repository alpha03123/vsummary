import {useWorkspaceRuntime} from "../../runtime/WorkspaceProvider";
import { lazy, Suspense, useState } from "react";

import { WorkspaceStateBlock } from "./shared/WorkspaceStateBlock";
import { WorkspaceToolGrid } from "./shared/WorkspaceToolGrid";
import { WorkspaceToolHeader } from "./shared/WorkspaceToolHeader";
import { buildWorkspaceToolExportActions } from "./workspaceToolExports";
import { isPlaygroundSeries, isSpecialSeries } from "../model/workspaceControllerConstants";
import {
  SERIES_TOOL_TILES,
  buildStudioToolOptions,
  resolveSeriesToolStatus,
  resolveToolMeta,
} from "./workspaceToolMeta";

const WorkspaceKnowledgeCardsView = lazy(() =>
  import("./views/WorkspaceKnowledgeCardsView").then((module) => ({
    default: module.WorkspaceKnowledgeCardsView,
  })),
);
const WorkspaceMindmapView = lazy(() =>
  import("./views/WorkspaceMindmapView").then((module) => ({
    default: module.WorkspaceMindmapView,
  })),
);
const WorkspaceNotesView = lazy(() =>
  import("./views/WorkspaceNotesView").then((module) => ({
    default: module.WorkspaceNotesView,
  })),
);
const WorkspaceAiSummaryView = lazy(() =>
  import("./views/WorkspaceAiSummaryView").then((module) => ({ default: module.WorkspaceAiSummaryView })),
);
const WorkspaceOverviewView = lazy(() =>
  import("./views/WorkspaceOverviewView").then((module) => ({
    default: module.WorkspaceOverviewView,
  })),
);
const WorkspacePreviewView = lazy(() =>
  import("./views/WorkspacePreviewView").then((module) => ({
    default: module.WorkspacePreviewView,
  })),
);
const WorkspaceSeriesHomeView = lazy(() =>
  import("./views/WorkspaceSeriesHomeView").then((module) => ({
    default: module.WorkspaceSeriesHomeView,
  })),
);
const WorkspaceSeriesMindmapView = lazy(() =>
  import("./views/WorkspaceSeriesMindmapView").then((module) => ({
    default: module.WorkspaceSeriesMindmapView,
  })),
);
const WorkspaceSeriesNotesView = lazy(() =>
  import("./views/WorkspaceSeriesNotesView").then((module) => ({
    default: module.WorkspaceSeriesNotesView,
  })),
);
const WorkspaceSeriesOverviewView = lazy(() =>
  import("./views/WorkspaceSeriesOverviewView").then((module) => ({
    default: module.WorkspaceSeriesOverviewView,
  })),
);

const WorkspaceStudyPlanView = lazy(() =>
  import("./views/WorkspaceStudyPlanView").then((module) => ({
    default: module.WorkspaceStudyPlanView,
  })),
);

const WorkspaceCoursewareView = lazy(() =>
  import("./views/WorkspaceCoursewareView").then((module) => ({
    default: module.WorkspaceCoursewareView,
  })),
);

const WorkspaceStudioHomeView = lazy(() =>
  import("./views/WorkspaceStudioHomeView").then((module) => ({
    default: module.WorkspaceStudioHomeView,
  })),
);

export function WorkspaceReadingPane({
  ui,
  tools,
  chat,
  summary,
  aiSummary,
  playerRef,
  playbackTime,
  followOverviewPlayback,
  onFollowOverviewPlaybackChange,
  mindmap,
  knowledgeCards,
  knowledgeCardsGenerating,
  knowledgeCardsGenerationProgress,
  knowledgeCardsFeedback,
  notes,
  activeSeries,
  selectedVideo,
  selectedContextType,
  selectedNode,
  previewUrl,
  preferenceStorage,
  playerSeekRequest,
  citationFocus,
  toolId,
  selectedChapterId,
  summaryLoading,
  aiSummaryLoading,
  generatingAiSummary,
  mindmapLoading,
  knowledgeCardsLoading,
  notesLoading,
  savingNote,
  isGeneratingMindmapSelectedVideo,
  isGeneratingSelectedVideo,
  seriesMindmap,
  seriesMindmapAvailable,
  seriesMindmapLoading,
  generatingSeriesMindmap,
  onGenerateSeriesMindmap,
  onSelectVideo,
  mindmapGenerationProgress,
  onSelectTool,
  onFocusNode,
  onSeek,
  onGenerateMindmap,
  onGenerateKnowledgeCards,
  onClearKnowledgeCardsFeedback,
  onOpenSeriesStudyPlan,
  onOpenVideoTool,
  onGenerateSeriesStudyPlan,
  onGenerateVideoCourseware,
  onGenerateAiSummary,
  onUpdateAiSummary,
  onCreateNote,
  onUpdateNote,
  onDeleteNote,
  onLoadTranscriptMarkdown,
  onLoadSummaryMarkdown,
  onUpdateSummary,
  onUpdateTranscript,
  onUploadSrt,
  onRestoreAutomaticTranscript,
  onOpenCitationReference,
  onPanelSelectTool = null,
  onDigestAvailability,
  embeddedInStudioPanel = false,
}) {
 const {api,host}=useWorkspaceRuntime();
  const isStudioHome = toolId === "studio";
  const [digestSeriesId, setDigestSeriesId] = useState(null);
  const isSeriesHome = toolId === "series-home";
  const isMindmapTool = toolId === "mindmap" || toolId === "series-mindmap";
  const isPlaygroundHome = isPlaygroundSeries(activeSeries) && !selectedVideo;
  const seriesVideos = activeSeries?.videos ?? [];
  const currentToolMeta = resolveToolMeta(toolId);
  const rawPreviewSource = tools?.preview?.previewUrl ?? previewUrl;
  const previewSource = rawPreviewSource ? api.resourceUrl(rawPreviewSource) : undefined;
  const previewSubtitleSource = tools?.preview?.subtitleUrl ?? null;
  const toolHeaderBadge = resolveSeriesOverviewBadge(toolId, seriesVideos);

  function openAiSummaryTranscript(reference) {
    if (!reference || !Number.isFinite(reference.seconds)) {
      return;
    }
    onOpenCitationReference?.({
      ...reference,
      videoId: reference.videoId || selectedVideo?.id,
    });
  }

  return (
    <section className="@container relative flex h-full w-full flex-col bg-transparent">
      {/* 面板宽度是拖拽的（最小 320px），字号与间距都比视口更早到临界点：
          这里按容器宽度整体收一档，否则窄面板下每层留白叠加起来要拉很长才换行。 */}
      <div className={`flex flex-1 flex-col ${isMindmapTool ? "overflow-hidden p-0" : "gap-3 overflow-auto p-4 @[480px]:gap-5 @[480px]:p-6"}`}>
        {!activeSeries ? (
          <WorkspaceStateBlock
            title="等待系列"
            description="请在左侧打开系列。"
            dashed
          />
        ) : (
          <div key={`${selectedContextType}:${toolId}:${selectedVideo?.id ?? activeSeries.id}`} className="motion-fade-scale flex h-full min-h-0 flex-col">
            {!embeddedInStudioPanel && !(isStudioHome && onPanelSelectTool) ? (
              <header className="mb-3 flex shrink-0 flex-col gap-3 border-b border-line/80 pb-3 @[480px]:mb-5 @[480px]:gap-5 @[480px]:pb-5">
              {isStudioHome ? (
                <WorkspaceHomeHeader
                  title={isPlaygroundHome ? activeSeries.title : summary?.title ?? selectedVideo?.title}
                  description={isPlaygroundHome ? "从左侧选择一个媒体文件。" : "选择一个工具。"}
                />
              ) : isSeriesHome ? (
                <WorkspaceHomeHeader
                  title={activeSeries.title}
                  description="可在对话栏中询问整个系列的内容。"
                >
                </WorkspaceHomeHeader>
              ) : (
                <WorkspaceToolHeader
                  meta={currentToolMeta}
                  badge={toolHeaderBadge}
                  aiGenerated={toolId !== "notes"}
                  onBack={() => onSelectTool("studio")}
                  exportActions={buildWorkspaceToolExportActions({
                    digestAvailable: host.features?.seriesDigest && digestSeriesId === activeSeries?.id,
                    activeSeries,
                    notes,
                    summary,
                    toolId,
                    selectedVideo,
                    tools,
                  })}
                />
              )}
              </header>
            ) : null}

            {/* The series overview pins each video's title; pull the scroller up over the pane's top padding
                so the title sticks right under the panel header instead of 24px below it. */}
            <div className={`relative min-h-0 flex-1 ${isMindmapTool ? "overflow-hidden" : "overflow-y-auto"} ${
              toolId === "series-overview" || toolId === "series-notes" ? "-mt-4 pt-4 @[480px]:-mt-6 @[480px]:pt-6" : ""
            }`}>
              <Suspense fallback={<WorkspaceToolLoadingState toolName={currentToolMeta.label} />}>
                  {isSeriesHome ? (
                    <div className="flex flex-col gap-6">
                      <WorkspaceToolGrid
                        items={buildSeriesToolItems({ activeSeries, seriesMindmapAvailable })}
                        onSelect={onSelectTool}
                      />
                      <WorkspaceSeriesHomeView activeSeries={activeSeries} />
                    </div>
                  ) : null}
                  {toolId === "series-mindmap" ? (
                    <WorkspaceSeriesMindmapView
                      seriesId={activeSeries.id}
                      seriesMindmap={seriesMindmap}
                      seriesMindmapAvailable={seriesMindmapAvailable}
                      seriesMindmapLoading={seriesMindmapLoading}
                      generatingSeriesMindmap={generatingSeriesMindmap}
                      selectedNode={selectedNode}
                      onFocusNode={onFocusNode}
                      onGenerateSeriesMindmap={onGenerateSeriesMindmap}
                      mindmapGenerationProgress={mindmapGenerationProgress}
                      theme={ui?.theme}
                    />
                  ) : null}
                  {toolId === "series-notes" ? (
                    <WorkspaceSeriesNotesView
                      activeSeries={activeSeries}
                      onSeek={(videoId, request) => onSelectVideo(activeSeries.id, videoId, request)}
                      onOpenVideoNotes={(videoId) => {
                        if (onOpenVideoTool) {
                          onOpenVideoTool(activeSeries.id, videoId, "notes");
                        } else {
                          onSelectVideo(activeSeries.id, videoId);
                          onSelectTool("notes");
                        }
                      }}
                    />
                  ) : null}
                  {toolId === "series-overview" ? (
                    <WorkspaceSeriesOverviewView
                      key={activeSeries.id}
                      activeSeries={activeSeries}
                      onAvailability={onDigestAvailability ?? setDigestSeriesId}
                      onPlay={(videoId, request) => {
                        if (host.features?.mediaPreview === false || activeSeries.videos.find(v => v.id === videoId)?.status === "source_missing") {
                          onOpenVideoTool?.(activeSeries.id, videoId, "overview", { ...request, videoId });
                        } else if (!Number.isFinite(request.seconds)) {
                          onOpenVideoTool?.(activeSeries.id, videoId, "preview");
                        } else {
                          onSelectVideo(activeSeries.id, videoId, request);
                        }
                      }}
                      onOpenVideoOverview={(videoId, request) => {
                        if (onOpenVideoTool) {
                          onOpenVideoTool(activeSeries.id, videoId, "overview", request ? { ...request, videoId } : null);
                        } else {
                          onSelectVideo(activeSeries.id, videoId);
                          onSelectTool("overview");
                        }
                      }}
                    />
                  ) : null}
                  {isStudioHome ? (
                    <div className="pb-8 pt-2">
                      {isPlaygroundHome ? (
                        <WorkspaceStateBlock
                          title="选择要处理的视频文件"
                          description=""
                          dashed
                        />
                      ) : (
                        <WorkspaceToolGrid
                          items={buildStudioToolOptions({
                            selectedContextType,
                            activeSeries,
                            selectedVideo,
                            tools,
                            seriesMindmapAvailable,
                            mediaPreviewEnabled: host.features?.mediaPreview !== false,
                            hasHostVideoPlayer: typeof host.renderVideoPlayer === "function",
                            isSpecialSeriesFlag: isSpecialSeries(activeSeries),
                          })}
                          onSelect={onSelectTool}
                        />
                      )}
                    </div>
                  ) : null}
                  {toolId === "overview" ? (
                    <WorkspaceOverviewView
                      ui={ui}
                      tools={tools}
                      summary={summary}
                      playbackTime={playbackTime}
                      followOverviewPlayback={followOverviewPlayback}
                      onFollowOverviewPlaybackChange={onFollowOverviewPlaybackChange}
                      selectedVideo={selectedVideo}
                      selectedChapterId={selectedChapterId}
                      citationFocus={citationFocus}
                      summaryLoading={summaryLoading}
                      canEdit={host.features?.contentEditing !== false}
                      isGeneratingSelectedVideo={isGeneratingSelectedVideo}
                      onSeek={onSeek}
                      onLoadTranscriptMarkdown={onLoadTranscriptMarkdown}
                      onLoadSummaryMarkdown={onLoadSummaryMarkdown}
                      onUpdateSummary={onUpdateSummary}
                      onUpdateTranscript={onUpdateTranscript}
                      onOpenAiSummary={() => onSelectTool("ai-summary")}
                      onUploadSrt={onUploadSrt}
                      onRestoreAutomaticTranscript={onRestoreAutomaticTranscript}
                    />
                  ) : null}
                  {toolId === "ai-summary" ? (
                    <WorkspaceAiSummaryView
                      aiSummary={aiSummary}
                      loading={aiSummaryLoading}
                      generating={generatingAiSummary || tools?.aiSummary?.status === "running"}
                      canGenerate={!(selectedVideo?.isLinked === true || selectedVideo?.status === "linked")}
                      canEdit={host.features?.aiSummaryEditing !== false}
                      canRegenerate={host.features?.sourceRegeneration !== false}
                      onGenerate={onGenerateAiSummary}
                      onUpdate={onUpdateAiSummary}
                      noteImageContext={activeSeries && selectedVideo ? { seriesId: activeSeries.id, videoId: selectedVideo.id, durationSeconds: Number.POSITIVE_INFINITY } : null}
                      onSeek={onSeek}
                      onOpenCitationReference={openAiSummaryTranscript}
                      onOpenTranscriptAtTime={openAiSummaryTranscript}
                    />
                  ) : null}
                  {toolId === "mindmap" ? (
                    <WorkspaceMindmapView
                      tools={tools}
                      mindmap={mindmap}
                      selectedNode={selectedNode}
                      mindmapLoading={mindmapLoading}
                      isGeneratingMindmapSelectedVideo={isGeneratingMindmapSelectedVideo}
                      onFocusNode={onFocusNode}
                      onGenerateMindmap={onGenerateMindmap}
                      seriesId={activeSeries?.id}
                      videoId={selectedVideo?.id}
                      mindmapGenerationProgress={mindmapGenerationProgress}
                      theme={ui?.theme}
                    />
                  ) : null}
                  {toolId === "knowledge-cards" ? (
                    <WorkspaceKnowledgeCardsView
                      tools={tools}
                      knowledgeCards={knowledgeCards}
                      knowledgeCardsGenerating={knowledgeCardsGenerating}
                      knowledgeCardsGenerationProgress={knowledgeCardsGenerationProgress}
                      knowledgeCardsFeedback={knowledgeCardsFeedback}
                      knowledgeCardsLoading={knowledgeCardsLoading}
                      onGenerateKnowledgeCards={onGenerateKnowledgeCards}
                      onClearKnowledgeCardsFeedback={onClearKnowledgeCardsFeedback}
                    />
                  ) : null}
                  {toolId === "study-plan" && selectedVideo && isSpecialSeries(activeSeries) ? (
                    <WorkspaceStateBlock title="学习计划仅用于课程" />
                  ) : null}
                  {toolId === "study-plan" && selectedVideo && !isSpecialSeries(activeSeries) ? (
                    // 视频的学习计划就是课程计划里包含这个视频的那几天，进度与课程计划共用。
                    <WorkspaceStudyPlanView
                      scope="video"
                      seriesId={activeSeries.id}
                      videoId={selectedVideo.id}
                      onOpenSeriesPlan={onOpenSeriesStudyPlan}
                      onOpenSegment={(segment) => (segment.video_id === selectedVideo.id
                        ? onSeek?.({
                          seconds: segment.start_seconds,
                          endSeconds: segment.end_seconds,
                          chapterTitle: segment.chapter_title,
                          reveal: true,
                        })
                        : onSelectVideo?.(activeSeries.id, segment.video_id, {
                          seconds: segment.start_seconds,
                          endSeconds: segment.end_seconds,
                          chapterTitle: segment.chapter_title,
                        }))}
                    />
                  ) : null}
                  {toolId === "series-study-plan" ? (
                    <WorkspaceStudyPlanView
                      scope="series"
                      seriesId={activeSeries.id}
                      seriesVideos={seriesVideos}
                      available={Boolean(seriesMindmapAvailable)}
                      onGenerate={onGenerateSeriesStudyPlan}
                      onOpenSegment={(segment) => onSelectVideo?.(activeSeries.id, segment.video_id, {
                        seconds: segment.start_seconds,
                        endSeconds: segment.end_seconds,
                        chapterTitle: segment.chapter_title,
                      })}
                    />
                  ) : null}
                  {toolId === "courseware" && selectedVideo ? (
                    <WorkspaceCoursewareView
                      seriesId={activeSeries?.id}
                      videoId={selectedVideo.id}
                      tools={tools}
                      onGenerate={onGenerateVideoCourseware}
                      onSeek={onSeek}
                    />
                  ) : null}
                  {toolId === "notes" ? (
                    <WorkspaceNotesView
                      notes={notes}
                      notesLoading={notesLoading}
                      savingNote={savingNote}
                      playbackTime={selectedVideo?.status === "source_missing" ? null : playbackTime}
                      playerRef={playerRef}
                      canInsertFrame={host.features?.noteFrames === true}
                      insertionHint={host.renderNoteInsertionHint?.({ seriesId: activeSeries?.id, videoId: selectedVideo?.id })}
                      onCreateNote={onCreateNote}
                      onUpdateNote={onUpdateNote}
                      onDeleteNote={onDeleteNote}
                      noteImageContext={activeSeries && selectedVideo ? {
                        seriesId: activeSeries.id,
                        videoId: selectedVideo.id,
                        durationSeconds: selectedVideo.durationSeconds > 0
                          ? selectedVideo.durationSeconds : Number.POSITIVE_INFINITY,
                      } : null}
                      onSeek={(request) => onSeek({ ...request, reveal: true })}
                    />
                  ) : null}
                  {toolId === "preview" ? (
                    <WorkspacePreviewView
                      previewSource={previewSource}
                      previewSubtitleSource={previewSubtitleSource}
                      previewSeekRequest={playerSeekRequest}
                      seriesId={activeSeries?.id}
                      videoId={selectedVideo?.id}
                      preferenceStorage={preferenceStorage}
                    />
                  ) : null}
              </Suspense>
            </div>
          </div>
        )}
      </div>
    </section>
  );
}

/**
 * 会话标题由用户/Agent 生成，可能整条只是一个分隔符（例如 "·"），
 * 之前会被原样渲染成卡片上的状态文字。这里先剥掉首尾装饰性标点，
 * 再截断；只有确实没有内容时才回退到"当前对话"。
 */
function buildSeriesToolItems({ activeSeries }) {
  const videos = activeSeries?.videos ?? [];
  const processedVideoCount = videos.filter((video) => video.processed).length;

  return Object.entries(SERIES_TOOL_TILES).map(([toolId, meta]) => ({
    id: toolId,
    meta,
    status: resolveSeriesToolStatus({ toolId, processedVideoCount, totalVideoCount: videos.length }),
  }));
}

function resolveSeriesOverviewBadge(toolId, videos) {
  if (toolId !== "series-overview" || !videos.length) {
    return null;
  }
  const generated = videos.filter((video) => video.processed).length;
  return `${generated} / ${videos.length} 视频概括`;
}

function WorkspaceHomeHeader({ title, description, children }) {
  return (
    <div className="flex flex-wrap items-start justify-between gap-4">
      <div className="min-w-[min(100%,20rem)] flex-1">
        <h2 className="break-words text-2xl font-bold leading-snug text-strong">{title}</h2>
        <p className="mt-2 text-sm text-subtle">{description}</p>
      </div>
      {children ? <div className="ml-auto shrink-0">{children}</div> : null}
    </div>
  );
}

function WorkspaceToolLoadingState({ toolName }) {
  return (
    <WorkspaceStateBlock
      title={`正在载入${toolName}`}
      loading
    />
  );
}
