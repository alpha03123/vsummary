import {useWorkspaceRuntime} from "../../runtime/WorkspaceProvider";
import {
  ArrowLeft,
  ArrowDown,
  Search,
  LoaderCircle,
  RefreshCw,
  Sparkles,
  FileVideo,
  AlertTriangle,
  CircleDashed,
  FolderKanban,
  Link2,
  ExternalLink,
  Trash2,
  Square,
  CheckSquare,
  MinusSquare,
  X,
  Pencil,
  FileArchive,
  Captions,
  LayoutGrid,
  Network,
  Download,
  ChevronDown,
  ChevronRight,
  Check,
  Folder,
  FolderOpen,
  FolderPlus,
  FolderMinus,
} from "lucide-react";
import { motion, AnimatePresence } from "framer-motion";
import { createPortal } from "react-dom";
import { useEffect, useMemo, useRef, useState } from "react";
import { buildVideoKey } from "../model/workspaceControllerUtils";
import { isBilibiliInboxSeries, isPlaygroundSeries } from "../model/workspaceControllerConstants";
import { useOutsidePointerUp } from "../../shared/lib/useOutsidePointerUp";
import { WorkspaceOverflowMenu } from "./shared/WorkspaceOverflowMenu";
import { WorkspaceSelectionBar } from "./shared/WorkspaceSelectionControls";
import { WorkspaceCover, formatDuration } from "./shared/WorkspaceCover";
import { AI_SUMMARY_TEMPLATES, getAiSummaryTemplate } from "../model/aiSummaryTemplates";
import {
  assignVideosToSeriesFolder,
  createSeriesFolder,
  dissolveSeriesFolder,
  loadSeriesFolders,
  loadVideoSort,
  persistSeriesFolders,
  persistVideoSort,
  pruneSeriesFoldersVideos,
  renameSeriesFolder,
  toggleSeriesFolderCollapsed,
} from "./seriesFolderGroups";
import { WorkspaceProviderSelect } from "./shared/WorkspaceSettingsControls";

const slideTransition = { type: "spring", stiffness: 350, damping: 25, mass: 0.8 };
const videoTitleOrder = new Intl.Collator("zh-CN", { numeric: true, sensitivity: "base" });
const VIDEO_SORT_OPTIONS = [
  { id: "episode", label: "按集数" },
  { id: "title", label: "按标题" },
  { id: "recent", label: "最近更新" },
];

// "第38集" → [38], "EP2" → [2], "4.10 连接查询" → [4, 10].
function episodeKey(title) {
  const text = String(title ?? "").normalize("NFKC");
  const match = text.match(/第\s*(\d+)\s*[集话期讲课章节回]/)
    ?? text.match(/(?:^|[^a-z])(?:ep|p)\.?\s*(\d+)/i)
    ?? text.match(/^\s*(\d+(?:[.\-_]\d+)*)/);
  return match ? match[1].split(/[.\-_]/).map(Number) : null;
}

function compareEpisodeKeys(left, right) {
  if (!left || !right) return (left ? 0 : 1) - (right ? 0 : 1);
  for (let index = 0; index < Math.max(left.length, right.length); index += 1) {
    const difference = (left[index] ?? -1) - (right[index] ?? -1);
    if (difference) return difference;
  }
  return 0;
}

// "按集数" follows the source's part order when every video carries one, otherwise the episode
// number in the titles. Mixed lists (B站导入, unrelated uploads) keep the order they came in.
function sortVideos(videos, mode) {
  const sorted = [...videos];
  if (mode === "title") {
    return sorted.sort((left, right) => videoTitleOrder.compare(left.title ?? "", right.title ?? ""));
  }
  if (mode === "recent") {
    return sorted.sort((left, right) => (Date.parse(right.updatedAt) || 0) - (Date.parse(left.updatedAt) || 0));
  }
  const sourceId = videos[0]?.sourceId;
  if (sourceId && videos.every((video) => video.sourceId === sourceId && video.itemIndex > 0)) {
    return sorted.sort((left, right) => left.itemIndex - right.itemIndex);
  }
  const keys = new Map(videos.map((video) => [video.id, episodeKey(video.title)]));
  const numberedCount = [...keys.values()].filter(Boolean).length;
  if (numberedCount < 2 || numberedCount * 2 < videos.length) {
    return sorted;
  }
  return sorted.sort((left, right) => compareEpisodeKeys(keys.get(left.id), keys.get(right.id)));
}


function AiSummaryTemplateMenu({ value, onChange, disabled = false }) {
  const [open, setOpen] = useState(false);
  const selectedTemplate = getAiSummaryTemplate(value);

  return (
    <WorkspaceOverflowMenu
      open={open}
      onOpenChange={setOpen}
      disabled={disabled}
      label={`选择 AI 概括风格（当前：${selectedTemplate.label}）`}
      placement="top"
      menuClassName="min-w-[150px]"
      triggerClassName="inline-flex min-h-[42px] shrink-0 items-center gap-1 border-l border-current/20 px-2.5 transition-colors hover:bg-black/5 active:bg-black/10 disabled:cursor-not-allowed disabled:opacity-50 dark:hover:bg-soft dark:active:bg-softer"
      triggerContent={
        <ChevronDown
          size={16}
          strokeWidth={2.5}
          className={`transition-transform duration-200 ${open ? "rotate-180" : ""}`}
        />
      }
    >
      {AI_SUMMARY_TEMPLATES.map((template) => {
        const selected = template.id === selectedTemplate.id;
        return (
          <button
            key={template.id}
            type="button"
            onClick={() => {
              onChange?.(template.id);
              setOpen(false);
            }}
            className={`flex w-full items-center justify-between gap-3 rounded-xl px-3 py-2 text-left text-xs font-semibold transition-colors ${selected
              ? "bg-accent/10 text-accent font-bold"
              : "text-body hover:bg-muted"
              }`}
          >
            <span>{template.label}</span>
            {selected ? <Check size={14} className="text-accent shrink-0" strokeWidth={2.5} /> : null}
          </button>
        );
      })}
    </WorkspaceOverflowMenu>
  );
}

function ProcessingModeMenu({ mode, onChange, disabled = false }) {
  const [open, setOpen] = useState(false);
  const targetMode = mode === "transcript" ? "summary" : "transcript";
  const targetLabel = targetMode === "transcript" ? "字幕模式" : "概括模式";

  return (
    <WorkspaceOverflowMenu
      open={open}
      onOpenChange={setOpen}
      disabled={disabled}
      label="切换处理模式"
      menuClassName="min-w-[148px]"
    >
      <ProcessingModeMenuItem
        mode={targetMode}
        label={targetLabel}
        onSelect={() => {
          onChange?.(targetMode);
          setOpen(false);
        }}
      />
    </WorkspaceOverflowMenu>
  );
}

function ProcessingModeMenuItem({ mode, label, onSelect }) {
  const Icon = mode === "transcript" ? Captions : Sparkles;
  return (
    <button
      type="button"
      onClick={onSelect}
      className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-xs font-semibold text-body transition-colors hover:bg-muted"
    >
      <Icon size={15} className="text-accent" />
      {label}
    </button>
  );
}

function VideoIndexBadge({ state, rebuilding, onRebuild }) {
  const labels = { missing: "索引缺失", stale: "索引已过期", failed: "索引不可用" };
  if (!labels[state]) return null;
  return (
    <span className="inline-flex items-center gap-1 text-xs font-medium text-warning">
      <AlertTriangle size={12} />
      {labels[state]}
      <button type="button" onClick={(event) => { event.stopPropagation(); onRebuild(); }}
        disabled={rebuilding} title={rebuilding ? "正在重建检索索引" : "重建检索索引"}
        aria-label="重建检索索引"
        className="inline-flex h-5 w-5 shrink-0 items-center justify-center rounded text-warning transition-colors hover:bg-warning/15 disabled:cursor-wait disabled:opacity-50">
        <RefreshCw size={12} className={rebuilding ? "animate-spin" : ""} />
      </button>
    </span>
  );
}

function StatusText({ icon: Icon, tone, title, children }) {
  return (
    <span className={`inline-flex items-center gap-1 text-xs font-medium ${tone}`} title={title}>
      <Icon size={12} />
      {children}
    </span>
  );
}

// A small status line under the title. Processed is the normal state and shows nothing.
function VideoBadge({ video }) {
  if (video.status === "source_missing") {
    return <StatusText icon={Link2} tone="text-warning" title="原始媒体文件当前不可访问，请重新链接媒体。">链接丢失</StatusText>;
  }
  if (!video.processed && (video.isLinked || video.status === "linked")) {
    return <StatusText icon={Link2} tone="text-warning">仅链接</StatusText>;
  }
  if (video.status === "downloading") {
    return <StatusText icon={ArrowDown} tone="text-info">下载中</StatusText>;
  }
  if (video.status === "untranscribable") {
    return <StatusText icon={AlertTriangle} tone="text-warning" title="没有可供转写使用的信息">无可转写信息</StatusText>;
  }
  if (video.processed) {
    return null;
  }
  if (video.hasTranscript) {
    return <StatusText icon={Captions} tone="text-subtle">已有字幕</StatusText>;
  }
  return <StatusText icon={CircleDashed} tone="text-faint">未处理</StatusText>;
}

export function getVideoGenerationButtonState({
  isGeneratingSeries,
  isGeneratingSelectedVideo,
  modelNeedsDownload,
  processed,
  hasTranscript = false,
  processingMode = "summary",
  sourceMissing = false,
}) {
  if (isGeneratingSeries) {
    return {
      disabled: true,
      label: "正在处理整个系列",
      tone: "busy",
    };
  }
  if (isGeneratingSelectedVideo) {
    return {
      disabled: false,
      label: processingMode === "transcript" ? "取消字幕获取" : "取消当前视频生成",
      tone: "danger",
    };
  }
  if (sourceMissing) {
    return {
      disabled: false,
      label: "链接媒体",
      tone: "primary",
    };
  }
  if (modelNeedsDownload) {
    return {
      disabled: false,
      label: "下载语音模型",
      tone: "primary",
    };
  }
  return {
    disabled: false,
    label: processingMode === "transcript"
      ? (hasTranscript ? "重新获取字幕" : "获取字幕文件")
      : (processed ? "重新生成 AI 概括" : "生成 AI 概括"),
    tone: "primary",
  };
}

export function getDeleteButtonState({ isGeneratingSeries, isGeneratingSelectedVideo }) {
  if (isGeneratingSeries || isGeneratingSelectedVideo) {
    return {
      disabled: true,
      label: "处理中",
    };
  }
  return {
    disabled: false,
    label: "删除当前视频",
  };
}

export function getSourceViewLabel(provider) {
  const labels = {
    bilibili: "在 Bilibili 中查看",
    douyin: "在抖音中查看",
    youtube: "在 YouTube 中查看",
  };
  return labels[provider] ?? "查看原媒体";
}

export function getVideoMediaIdentifier(video) {
  return video.sourceId || video.sourceName;
}

function PanelFooter({
  allowSourceRegeneration = true,
  summaryStyleInFooter = true,
  selectedContextType,
  selectedVideo,
  isGeneratingSelectedVideo,
  isGeneratingSeries,
  seriesGenerationQueue,
  downloadingVideoKey,
  activeSeries,
  currentAsrModel,
  ragModels,
  downloadProgress,
  downloadError,
  downloadErrorKey,
  onGenerateVideo,
  onProcessLinkedVideo,
  onRelinkVideo,
  onGenerateSeries,
  onCancelGeneration,
  onDownloadVideo,
  onAddPlaygroundVideo,
  onRequestRenameCurrentVideo,
  onRequestDeleteCurrentVideo,
  onOpenSettings,
  processingMode,
  onChangeProcessingMode,
}) {
  const isPlayground = isPlaygroundSeries(activeSeries);
  const modelNeedsDownload = currentAsrModel != null && !currentAsrModel.downloaded;
  const embeddingModel = ragModels?.find((model) => model.key === "embedding") ?? null;
  const embeddingNeedsDownload = embeddingModel != null && !embeddingModel.downloaded;
  const selectedVideoIsDownloading =
    activeSeries?.id && selectedVideo?.id && downloadingVideoKey === buildVideoKey(activeSeries.id, selectedVideo.id);
  const sourceViewLabel = getSourceViewLabel(selectedVideo?.provider);
  const hasSelectedVideoDownloadError =
    activeSeries?.id && selectedVideo?.id && downloadErrorKey === buildVideoKey(activeSeries.id, selectedVideo.id);
  const [footerOverflowOpen, setFooterOverflowOpen] = useState(false);
  const [aiSummaryTemplate, setAiSummaryTemplate] = useState("general");
  const [relinkHoverOpen, setRelinkHoverOpen] = useState(false);
  const [relinkPortalRect, setRelinkPortalRect] = useState(null);
  const relinkTriggerRef = useRef(null);
  const relinkCloseTimerRef = useRef(null);

  function openRelinkHover() {
    if (relinkCloseTimerRef.current) {
      window.clearTimeout(relinkCloseTimerRef.current);
      relinkCloseTimerRef.current = null;
    }
    const bounds = relinkTriggerRef.current?.getBoundingClientRect();
    if (bounds) {
      setRelinkPortalRect({
        left: bounds.left,
        width: bounds.width,
        bottom: window.innerHeight - bounds.top + 6,
      });
    }
    setRelinkHoverOpen(true);
  }

  function scheduleCloseRelinkHover() {
    if (relinkCloseTimerRef.current) {
      window.clearTimeout(relinkCloseTimerRef.current);
    }
    relinkCloseTimerRef.current = window.setTimeout(() => {
      setRelinkHoverOpen(false);
    }, 140);
  }

  if (selectedContextType === "playground" || (isPlayground && !selectedVideo)) {
    return (
      <div className="workspace-toolbar-surface p-4 pr-6 border-t border-line/80 flex-shrink-0">
        <div className="mb-1">

          <h3 className="text-sm font-bold text-body">Playground Workspace</h3>
        </div>
        <p className="text-xs leading-relaxed text-subtle">
          添加或选择一个视频
        </p>
      </div>
    );
  }

  if (selectedContextType === "series") {
    const queueIsActive =
      seriesGenerationQueue != null &&
      seriesGenerationQueue.seriesId === activeSeries?.id &&
      (seriesGenerationQueue.status === "running" || seriesGenerationQueue.status === "cancelling");
    const queueLabel = queueIsActive
      ? `已完成 ${seriesGenerationQueue.completed}/${seriesGenerationQueue.total}`
      : null;
    const seriesVideos = activeSeries?.videos ?? [];
    const seriesComplete = seriesVideos.length > 0 && seriesVideos.every((video) =>
      processingMode === "transcript" ? video.hasTranscript : video.processed);
    const seriesHasProcessed = seriesVideos.some((video) => video.processed);
    const seriesHasMissingMedia = seriesVideos.some((video) => video.status === "source_missing");
    return (
      <div className="workspace-toolbar-surface p-4 pr-6 border-t border-line/80 flex-shrink-0">
        {/* Only what blocks the next step: summaries first (the model alone would not unlock the
            chat), then the retrieval model as a quiet link. The selected sidebar row already says
            which scope this is. */}
        {!seriesHasProcessed || embeddingNeedsDownload ? (
          <p className="mb-3 text-xs leading-relaxed text-subtle">
            {!seriesHasProcessed
              ? "系列中暂无已生成 AI 概括的视频。"
              : <>对整个系列提问需要检索模型。<button type="button" onClick={onOpenSettings} className="ml-1 font-semibold text-accent hover:underline">去下载</button></>}
          </p>
        ) : null}
        <div>
          {queueIsActive ? (
            <div className="mb-3 rounded-2xl border border-accent/20 bg-accent/8 px-3 py-2 text-xs text-subtle">
              <div className="flex items-center justify-between gap-2 font-semibold text-accent">
                <span>{seriesGenerationQueue.status === "cancelling" ? "正在取消全部处理" : processingMode === "transcript" ? "正在获取全部字幕" : "正在处理全部视频"}</span>
                <span>{queueLabel}</span>
              </div>
            </div>
          ) : null}
          {seriesHasMissingMedia && onRelinkVideo ? (
            <button
              type="button"
              onClick={() => onRelinkVideo?.({ mode: "folder", seriesId: activeSeries?.id })}
              className="mb-2 flex w-full items-center justify-center gap-2 rounded-xl border border-warning-border/80 bg-warning-subtle/80 px-4 py-2 text-xs font-semibold text-warning transition-colors hover:bg-warning/15"
            >
              <FolderKanban size={14} />
              选择文件夹重新链接（按文件名匹配）
            </button>
          ) : null}
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={isGeneratingSeries ? onCancelGeneration : onGenerateSeries}
              disabled={isGeneratingSeries ? !onCancelGeneration : seriesComplete}
              className={`min-w-0 flex-1 inline-flex items-center justify-center gap-2 rounded-xl px-4 py-2 text-sm font-semibold transition-all ${isGeneratingSeries
                ? "btn-danger-ghost border border-danger-border text-danger"
                : seriesComplete
                  ? "cursor-default border border-line text-faint"
                  : "bg-accent text-on-accent shadow-sm hover:bg-accent/90"
                }`}
            >
              {isGeneratingSeries ? (
                <>
                  <LoaderCircle size={16} className="animate-spin" />
                  {onCancelGeneration ? "取消处理整个系列" : "正在处理整个系列"}
                </>
              ) : (
                <>
                  {seriesComplete ? <Check size={16} strokeWidth={2.5} /> : processingMode === "transcript" ? <Captions size={16} strokeWidth={2.5} /> : <Sparkles size={16} strokeWidth={2.5} />}
                  {seriesComplete
                    ? (processingMode === "transcript" ? "全部字幕已获取" : "系列已全部生成")
                    : processingMode === "transcript" ? "获取全部视频字幕" : "处理全部系列视频"}
                </>
              )}
            </button>
            {onChangeProcessingMode ? <ProcessingModeMenu mode={processingMode} onChange={onChangeProcessingMode} disabled={isGeneratingSeries} /> : null}
          </div>
        </div>
      </div>
    );
  }

  if (!selectedVideo) {
    return (
      <div className="workspace-toolbar-surface p-4 pr-6 border-t border-line/80 flex justify-center items-center h-[98px]">
        <p className="text-xs text-faint font-medium">可选择整个系列，或点某个视频进入视频工具</p>
      </div>
    );
  }

  if (selectedVideo.status === "downloading") {
    const hasDownloadProgress = typeof downloadProgress === "number" && Number.isFinite(downloadProgress) && downloadProgress > 0;
    const pct = hasDownloadProgress ? Math.max(0, Math.min(100, downloadProgress)) : null;
    return (
      <div className="workspace-toolbar-surface p-4 pr-6 border-t border-line/80 flex-shrink-0">
        <div className="mb-3">
          <p className="text-xs font-bold text-subtle tracking-wider uppercase mb-1 drop-shadow-sm">下载中</p>
          <h3 className="text-sm font-bold text-body truncate">{selectedVideo.title}</h3>
        </div>
        <div className="relative w-full overflow-hidden rounded-full bg-softer h-2.5 mb-1.5">
          {hasDownloadProgress ? (
            <div
              className="bg-accent h-2.5 rounded-full transition-all duration-300"
              style={{ width: `${pct}%` }}
            />
          ) : (
            <motion.div
              className="absolute inset-y-0 left-0 w-1/3 rounded-full bg-accent"
              initial={{ x: "-120%" }}
              animate={{ x: "320%" }}
              transition={{ duration: 1.1, repeat: Infinity, ease: "easeInOut" }}
            />
          )}
        </div>
        <p className="text-xs text-subtle font-medium">
          {hasDownloadProgress ? `${pct.toFixed(0)}% 完成` : "下载中"}
        </p>
        <button
          type="button"
          onClick={() => onDownloadVideo?.(selectedVideo)}
          className="btn-danger-ghost mt-3 inline-flex w-full items-center justify-center gap-2 rounded-2xl px-4 py-2.5 text-sm font-semibold"
        >
          <X size={15} />
          取消下载
        </button>
      </div>
    );
  }

  if (!selectedVideo.processed && (selectedVideo.isLinked || selectedVideo.status === "linked")) {
    return (
      <div className="workspace-toolbar-surface p-4 pr-6 border-t border-line/80 flex-shrink-0">
        <div className="mb-2">
          <div className="flex items-center justify-between gap-2">
            <p className="text-xs font-bold text-subtle tracking-wider uppercase drop-shadow-sm">当前视频</p>
            <div className="flex shrink-0 items-center gap-1">
            <button type="button" onClick={onRequestRenameCurrentVideo} className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-faint transition-colors hover:bg-soft hover:text-accent" title="重命名视频" aria-label="重命名视频"><Pencil size={14} /></button>
            <WorkspaceOverflowMenu
              open={footerOverflowOpen}
              onOpenChange={setFooterOverflowOpen}
              placement="bottom"
              menuClassName="min-w-[160px]"
            >
                  {onChangeProcessingMode && <ProcessingModeMenuItem
                    mode={processingMode === "transcript" ? "summary" : "transcript"}
                    label={processingMode === "transcript" ? "概括模式" : "字幕模式"}
                    onSelect={() => {
                      onChangeProcessingMode?.(processingMode === "transcript" ? "summary" : "transcript");
                      setFooterOverflowOpen(false);
                    }}
                  />}
                  {selectedVideo.sourceUrl && selectedVideo.provider !== "chaoxing" ? (
                    <a
                      href={selectedVideo.sourceUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      onClick={() => setFooterOverflowOpen(false)}
                      className="flex w-full items-center gap-2 px-4 py-2.5 text-xs font-medium text-body hover:bg-muted"
                      title={sourceViewLabel}
                    >
                      <ExternalLink size={14} />
                      {sourceViewLabel}
                    </a>
                  ) : null}
                  <button
                    type="button"
                    onClick={() => {
                      setFooterOverflowOpen(false);
                      onRequestDeleteCurrentVideo?.();
                    }}
                    className="flex w-full items-center gap-2 px-4 py-2.5 text-xs font-medium text-danger hover:bg-danger-subtle"
                  >
                    <Trash2 size={14} />
                    删除当前视频
                  </button>
            </WorkspaceOverflowMenu>
            </div>
          </div>
          <h3 className="mt-1 line-clamp-2 text-sm font-bold leading-snug text-body" title={selectedVideo.title}>{selectedVideo.title}</h3>
        </div>
        <button
          type="button"
          className={`w-full inline-flex items-center justify-center gap-2 rounded-2xl px-4 py-2.5 text-sm font-semibold transition-colors ${selectedVideoIsDownloading || isGeneratingSelectedVideo
              ? "btn-danger-ghost border border-danger-border text-danger"
              : "border border-accent/40 bg-accent/8 text-accent hover:bg-accent/14 hover:border-accent/60"
            }`}
          onClick={isGeneratingSelectedVideo
            ? onCancelGeneration
            : () => onDownloadVideo?.(selectedVideo)}
          disabled={isGeneratingSelectedVideo && !onCancelGeneration}
        >
          {isGeneratingSelectedVideo || selectedVideoIsDownloading ? <X size={16} strokeWidth={2.5} /> : <ArrowDown size={16} strokeWidth={2.5} />}
          {isGeneratingSelectedVideo ? (onCancelGeneration ? "取消当前处理" : "正在处理") : selectedVideoIsDownloading ? "取消下载" : "下载视频"}
        </button>
        {hasSelectedVideoDownloadError && downloadError ? (
          <div role="alert" className="mt-3 rounded-xl border border-danger-border bg-danger-subtle px-3 py-2.5 text-xs leading-5 text-danger">
            <p className="font-semibold">下载失败</p>
            <p className="mt-0.5">{downloadError}</p>
          </div>
        ) : null}
      </div>
    );
  }

  const videoGenerationButton = getVideoGenerationButtonState({
    isGeneratingSeries,
    isGeneratingSelectedVideo,
    modelNeedsDownload,
    processed: selectedVideo.processed,
    hasTranscript: selectedVideo.hasTranscript,
    processingMode,
    sourceMissing: selectedVideo.status === "source_missing",
  });
  const regenerationLocked =
    !allowSourceRegeneration &&
    selectedVideo.processed &&
    !isGeneratingSelectedVideo &&
    selectedVideo.status !== "source_missing";
  if (regenerationLocked) {
    videoGenerationButton.disabled = true;
    videoGenerationButton.label = '产物已生成';
  }
  const deleteButton = getDeleteButtonState({
    isGeneratingSeries,
    isGeneratingSelectedVideo,
  });

  // Hosts that ask before generating (Cloud) choose the style in that confirmation instead.
  const showAiSummaryTemplateMenu = summaryStyleInFooter && processingMode === "summary" && selectedVideo.status !== "source_missing" && !regenerationLocked;
  const generationControlClass = videoGenerationButton.tone === "danger"
    ? "btn-danger-ghost border border-danger-border text-danger"
    : videoGenerationButton.tone === "busy"
      ? "motion-busy-button bg-softer text-subtle"
      : "border border-accent/40 bg-accent/8 text-accent";

  return (
    <div className="workspace-toolbar-surface p-4 pr-6 border-t border-line/80 flex-shrink-0">
      <div className="mb-2">
        <div className="flex items-center justify-between gap-2">
          <p className="text-xs font-bold text-subtle tracking-wider uppercase drop-shadow-sm">当前视频</p>
          <div className="flex shrink-0 items-center gap-1">
            <button type="button" onClick={onRequestRenameCurrentVideo} className="inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-faint transition-colors hover:bg-soft hover:text-accent" title="重命名视频" aria-label="重命名视频"><Pencil size={14} /></button>
            <WorkspaceOverflowMenu
              open={footerOverflowOpen}
              onOpenChange={setFooterOverflowOpen}
              placement="bottom"
              menuClassName="min-w-[160px]"
            >
              {onChangeProcessingMode && <ProcessingModeMenuItem
                mode={processingMode === "transcript" ? "summary" : "transcript"}
                label={processingMode === "transcript" ? "概括模式" : "字幕模式"}
                onSelect={() => {
                  onChangeProcessingMode?.(processingMode === "transcript" ? "summary" : "transcript");
                  setFooterOverflowOpen(false);
                }}
              />}
              {selectedVideo.sourceUrl && selectedVideo.provider !== "chaoxing" ? (
                <a
                  href={selectedVideo.sourceUrl}
                  target="_blank"
                  rel="noopener noreferrer"
                  onClick={() => setFooterOverflowOpen(false)}
                  className="flex w-full items-center gap-2 px-4 py-2.5 text-xs font-medium text-body hover:bg-muted"
                  title={sourceViewLabel}
                >
                  <ExternalLink size={14} />
                  {sourceViewLabel}
                </a>
              ) : null}
              <button
                type="button"
                disabled={deleteButton.disabled}
                onClick={() => {
                  setFooterOverflowOpen(false);
                  onRequestDeleteCurrentVideo?.();
                }}
                className="flex w-full items-center gap-2 px-4 py-2.5 text-xs font-medium text-danger hover:bg-danger-subtle disabled:cursor-not-allowed disabled:opacity-50"
              >
                <Trash2 size={14} />
                {deleteButton.disabled ? deleteButton.label : "删除当前视频"}
              </button>
            </WorkspaceOverflowMenu>
          </div>
        </div>
        <h3 className="mt-1 line-clamp-2 text-sm font-bold leading-snug text-body" title={selectedVideo.title}>{selectedVideo.title}</h3>
      </div>
      {modelNeedsDownload ? (
        <div className="mb-3 rounded-2xl border border-warning-border/80 bg-warning-subtle/80 px-4 py-3 text-xs leading-6 text-warning">
          当前语音模型 `{currentAsrModel.label}` 尚未下载，请先到设置中下载后再生成 AI 概括。
        </div>
      ) : null}
      <div
        ref={relinkTriggerRef}
        className="relative"
        onMouseEnter={() => {
          if (selectedVideo.status === "source_missing") openRelinkHover();
        }}
        onMouseLeave={scheduleCloseRelinkHover}
      >
        {selectedVideo.status === "source_missing" && relinkHoverOpen && relinkPortalRect && typeof document !== "undefined"
          ? createPortal(
              <div
                onMouseEnter={openRelinkHover}
                onMouseLeave={scheduleCloseRelinkHover}
                style={{
                  left: relinkPortalRect.left,
                  width: relinkPortalRect.width,
                  bottom: relinkPortalRect.bottom,
                }}
                className="fixed z-[70] flex flex-col gap-1 rounded-2xl border border-line bg-surface p-1.5 shadow-xl motion-fade-scale"
              >
                <button
                  type="button"
                  onClick={() => {
                    setRelinkHoverOpen(false);
                    onRelinkVideo?.({ mode: "folder", videoId: selectedVideo.id });
                  }}
                  className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-xs font-semibold text-body transition-colors hover:bg-accent/10 hover:text-accent"
                >
                  <FolderKanban size={14} className="shrink-0 text-accent" />
                  <span>选择文件夹重新链接（按文件名匹配）</span>
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setRelinkHoverOpen(false);
                    onRelinkVideo?.({ mode: "file", videoId: selectedVideo.id });
                  }}
                  className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-xs font-semibold text-body transition-colors hover:bg-muted"
                >
                  <Link2 size={14} className="shrink-0 text-subtle" />
                  <span>选择单个媒体文件</span>
                </button>
              </div>,
              document.body,
            )
          : null}
        <div className={`flex w-full overflow-hidden rounded-2xl ${generationControlClass}`}>
          <button
            type="button"
            className={`min-w-0 flex-1 inline-flex items-center justify-center gap-2 px-4 py-2.5 text-sm font-semibold transition-colors ${videoGenerationButton.tone === "primary" ? "hover:bg-accent/14 active:scale-[0.98]" : "disabled:cursor-not-allowed"}`}
            onClick={
              videoGenerationButton.tone === "danger"
                ? onCancelGeneration
                : modelNeedsDownload
                  ? onOpenSettings
                  : selectedVideo.status === "source_missing"
                    ? () => onRelinkVideo?.({ mode: "file", videoId: selectedVideo.id })
                    : () => onGenerateVideo?.(aiSummaryTemplate)
            }
            disabled={videoGenerationButton.disabled || (isGeneratingSelectedVideo && !onCancelGeneration)}
          >
            {videoGenerationButton.tone === "danger" || videoGenerationButton.tone === "busy" ? (
              <>
                <LoaderCircle size={16} strokeWidth={2.5} className="animate-spin" />
                {isGeneratingSelectedVideo && !onCancelGeneration ? "正在处理" : videoGenerationButton.label}
              </>
            ) : modelNeedsDownload ? (
              <>
                <ArrowDown size={16} strokeWidth={2.5} />
                {videoGenerationButton.label}
              </>
            ) : (
              <>
                {selectedVideo.status === "source_missing" ? <Link2 size={16} strokeWidth={2.5} /> : <Sparkles size={16} strokeWidth={2.5} />}
                {videoGenerationButton.label}
              </>
            )}
          </button>
          {selectedVideo.status === "source_missing" ? (
            <button
              type="button"
              onClick={() => onRelinkVideo?.({ mode: "folder", videoId: selectedVideo.id })}
              title="选择文件夹（按文件名批量重新链接）"
              aria-label="选择文件夹重新链接"
              className="inline-flex min-h-[42px] shrink-0 items-center gap-1 border-l border-current/20 px-3 text-xs font-semibold transition-colors hover:bg-black/5 active:bg-black/10 dark:hover:bg-soft dark:active:bg-softer"
            >
              <FolderKanban size={15} />
            </button>
          ) : null}
          {showAiSummaryTemplateMenu ? (
            <AiSummaryTemplateMenu
              value={aiSummaryTemplate}
              onChange={setAiSummaryTemplate}
              disabled={videoGenerationButton.disabled || modelNeedsDownload}
            />
          ) : null}
        </div>
      </div>
      {processingMode === "transcript" || showAiSummaryTemplateMenu ? (
        <p className="mt-1.5 text-xs text-faint">
          {processingMode === "transcript"
            ? "仅获取字幕"
            : `将直接生成风格为“${getAiSummaryTemplate(aiSummaryTemplate).label}”的概括`}
        </p>
      ) : null}
    </div>
  );
}
export function WorkspaceLibraryPanel({
  allowSourceRegeneration = true,
  summaryStyleInFooter = true,
  activeSeries,
  preferenceStorage = null,
  indexSnapshot = null,
  selectedContextType,
  selectedVideo,
  isGeneratingSelectedVideo,
  isGeneratingSeries,
  seriesGenerationQueue,
  downloadingVideoKey,
  currentAsrModel,
  ragModels,
  onEnterLibraryHome,
  onSelectSeriesContext,
  onSelectVideo,
  onGenerateVideo,
  onProcessLinkedVideo,
  onRelinkVideo,
  onGenerateSeries,
  onGenerateSelectedVideos = null,
  onCancelGeneration,
  onDownloadVideo,
  onAddPlaygroundVideo,
  onAddSeriesVideo,
  onDeleteSeries,
  onRequestRenameSeries,
  onRequestRenameCurrentVideo,
  onRequestDeleteCurrentVideo,
  onRequestDeleteSeries,
  onRequestBulkDelete,
  seriesHasActiveWork = false,
  activeWorkSummary = "",
  bulkDeleteResult = null,
  downloadProgress,
  downloadError,
  downloadErrorKey,
  onOpenSettings,
  processingMode = "summary",
  onChangeProcessingMode,
}) {
 const {api,host}=useWorkspaceRuntime();
  const [indexRebuildPending, setIndexRebuildPending] = useState(false);
  const [indexRebuildError, setIndexRebuildError] = useState(null);
  useEffect(() => { setIndexRebuildPending(false); }, [indexSnapshot]);
  const rebuildIndex = async () => {
    setIndexRebuildPending(true);
    setIndexRebuildError(null);
    try {
      await api.fetchJson("/api/workspace/index/refresh", { method: "POST" });
    } catch (error) {
      setIndexRebuildPending(false);
      setIndexRebuildError(error instanceof Error ? error.message : "提交重建任务失败");
    }
  };
  const videos = activeSeries?.videos ?? [];
  const isPlayground = isPlaygroundSeries(activeSeries);
  const isBilibiliInbox = isBilibiliInboxSeries(activeSeries);
  const isLinkedSeries = Boolean(activeSeries?.isLinked);
  // One video: the series scope adds nothing, so the sidebar does not offer it (selecting opens the video).
  const showSeriesScope = !isPlayground && (isBilibiliInbox || videos.length !== 1);
  // Hosts without source paths (Cloud) keep uploads, not a folder on disk.
  const seriesKindLabel = isPlayground ? "单个视频" : isBilibiliInbox ? "B站导入" : isLinkedSeries ? "链接系列" : host.features?.sourcePaths === false ? "上传的视频" : "本地文件夹";
  const [filterText, setFilterText] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [videoSort, setVideoSortState] = useState(() => loadVideoSort(activeSeries?.id, preferenceStorage));
  const setVideoSort = (mode) => {
    setVideoSortState(mode);
    persistVideoSort(activeSeries?.id, mode, preferenceStorage);
  };
  const [selectedVideoIds, setSelectedVideoIds] = useState([]);
  const [overflowOpen, setOverflowOpen] = useState(false);
  const [seriesExportOpen, setSeriesExportOpen] = useState(false);
  const [seriesExportScope, setSeriesExportScope] = useState("all");
  const [folderState, setFolderState] = useState(() => loadSeriesFolders(activeSeries?.id, preferenceStorage));
  const [creatingFolderOpen, setCreatingFolderOpen] = useState(false);
  const [newFolderName, setNewFolderName] = useState("");
  const [editingFolderId, setEditingFolderId] = useState(null);
  const [editingFolderName, setEditingFolderName] = useState("");
  const [openFolderMenuId, setOpenFolderMenuId] = useState(null);
  const [bulkFolderMenuOpen, setBulkFolderMenuOpen] = useState(false);
  const [bulkNewFolderName, setBulkNewFolderName] = useState("");
  const lastAnchorVideoIdRef = useRef(null);

  const updateFolderState = (updater) => {
    setFolderState((current) => {
      const next = typeof updater === "function" ? updater(current) : updater;
      if (next !== current && activeSeries?.id) {
        persistSeriesFolders(activeSeries.id, next, preferenceStorage);
      }
      return next;
    });
  };

  useEffect(() => {
    setFolderState(loadSeriesFolders(activeSeries?.id, preferenceStorage));
    setVideoSortState(loadVideoSort(activeSeries?.id, preferenceStorage));
    setCreatingFolderOpen(false);
    setNewFolderName("");
    setEditingFolderId(null);
    setEditingFolderName("");
    setOpenFolderMenuId(null);
    setBulkFolderMenuOpen(false);
    setBulkNewFolderName("");
    lastAnchorVideoIdRef.current = null;
  }, [activeSeries?.id, preferenceStorage]);

  useEffect(() => {
    const existingIds = new Set(videos.map((video) => video.id));
    setSelectedVideoIds((current) => current.filter((videoId) => existingIds.has(videoId)));
    setFolderState((current) => {
      const pruned = pruneSeriesFoldersVideos(current, existingIds);
      if (pruned !== current && activeSeries?.id) {
        persistSeriesFolders(activeSeries.id, pruned, preferenceStorage);
      }
      return pruned;
    });
  }, [activeSeries?.id, preferenceStorage, videos]);

  const normalizedFilter = filterText.trim().toLowerCase();
  const hasActiveFilter = Boolean(normalizedFilter) || statusFilter !== "all";
  const isVideoCompleteForMode = (video) => processingMode === "transcript" ? video.hasTranscript : video.processed;
  const generatedCount = useMemo(() => videos.filter(isVideoCompleteForMode).length, [processingMode, videos]);
  const pendingCount = useMemo(() => videos.filter((video) => !isVideoCompleteForMode(video)).length, [processingMode, videos]);
  const sortedVideos = useMemo(() => sortVideos(videos, videoSort), [videos, videoSort]);
  const filteredVideos = useMemo(() => {
    return sortedVideos.filter((video) => {
      if (statusFilter === "generated" && !isVideoCompleteForMode(video)) {
        return false;
      }
      if (statusFilter === "pending" && isVideoCompleteForMode(video)) {
        return false;
      }
      if (!normalizedFilter) {
        return true;
      }
      const haystacks = [video.title, video.sourceName, video.sourceUrl, video.coreProblem]
        .filter((value) => typeof value === "string")
        .map((value) => value.toLowerCase());
      return haystacks.some((value) => value.includes(normalizedFilter));
    });
  }, [normalizedFilter, processingMode, statusFilter, sortedVideos]);

  const folderGroups = useMemo(() => {
    if (isPlayground || folderState.folders.length === 0) {
      return [];
    }
    return folderState.folders
      .map((folder) => ({
        folder,
        videos: filteredVideos.filter((video) => folderState.videoFolderMap[video.id] === folder.id),
      }))
      .filter((group) => !hasActiveFilter || group.videos.length > 0);
  }, [filteredVideos, folderState.folders, folderState.videoFolderMap, hasActiveFilter, isPlayground]);

  const ungroupedVideos = useMemo(() => {
    if (isPlayground || folderState.folders.length === 0) {
      return filteredVideos;
    }
    return filteredVideos.filter((video) => !folderState.videoFolderMap[video.id]);
  }, [filteredVideos, folderState.folders.length, folderState.videoFolderMap, isPlayground]);

  const visibleOrderedVideoIds = useMemo(() => {
    const ids = [];
    for (const group of folderGroups) {
      if (!group.folder.collapsed) {
        for (const video of group.videos) {
          ids.push(video.id);
        }
      }
    }
    for (const video of ungroupedVideos) {
      ids.push(video.id);
    }
    return ids;
  }, [folderGroups, ungroupedVideos]);

  const selectedVideoSet = useMemo(() => new Set(selectedVideoIds), [selectedVideoIds]);
  const selectedCount = selectedVideoIds.length;
  const pendingSelectedVideoIds = useMemo(
    () => videos
      .filter((video) => selectedVideoSet.has(video.id) && !isVideoCompleteForMode(video))
      .map((video) => video.id),
    [processingMode, selectedVideoSet, videos],
  );
  const selectedHasFolderAssignment = useMemo(
    () => selectedVideoIds.some((videoId) => Boolean(folderState.videoFolderMap[videoId])),
    [folderState.videoFolderMap, selectedVideoIds],
  );
  const canGenerateSelected = Boolean(onGenerateSelectedVideos || onGenerateSeries);

  const triggerGenerateSelected = (videoIds) => {
    if (!videoIds.length || seriesHasActiveWork || isGeneratingSeries) {
      return;
    }
    if (onGenerateSelectedVideos) {
      onGenerateSelectedVideos(videoIds);
    } else {
      onGenerateSeries?.({ videoIds });
    }
    setSelectedVideoIds([]);
    setBulkFolderMenuOpen(false);
  };

  const toggleVideoSelection = (videoId) => {
    setSelectedVideoIds((current) => current.includes(videoId)
      ? current.filter((id) => id !== videoId)
      : [...current, videoId]);
  };

  const applyRangeSelection = (targetVideoId) => {
    const targetIndex = visibleOrderedVideoIds.indexOf(targetVideoId);
    if (targetIndex < 0) {
      toggleVideoSelection(targetVideoId);
      lastAnchorVideoIdRef.current = targetVideoId;
      return;
    }
    const anchorId = lastAnchorVideoIdRef.current ?? selectedVideo?.id ?? targetVideoId;
    const anchorIndex = visibleOrderedVideoIds.indexOf(anchorId);
    if (anchorIndex < 0) {
      toggleVideoSelection(targetVideoId);
      lastAnchorVideoIdRef.current = targetVideoId;
      return;
    }
    const start = Math.min(anchorIndex, targetIndex);
    const end = Math.max(anchorIndex, targetIndex);
    const rangeIds = visibleOrderedVideoIds.slice(start, end + 1);
    const shouldSelect = !selectedVideoSet.has(targetVideoId);
    setSelectedVideoIds((current) => {
      const nextSet = new Set(current);
      for (const id of rangeIds) {
        if (shouldSelect) {
          nextSet.add(id);
        } else {
          nextSet.delete(id);
        }
      }
      return [...nextSet];
    });
    lastAnchorVideoIdRef.current = targetVideoId;
  };

  const handleVideoRowClick = (event, video) => {
    if (!isPlayground && !seriesHasActiveWork) {
      if (event.shiftKey) {
        event.preventDefault();
        window.getSelection?.()?.removeAllRanges?.();
        applyRangeSelection(video.id);
        return;
      }
      if (event.ctrlKey || event.metaKey) {
        event.preventDefault();
        toggleVideoSelection(video.id);
        lastAnchorVideoIdRef.current = video.id;
        return;
      }
    }
    lastAnchorVideoIdRef.current = video.id;
    onSelectVideo(activeSeries.id, video.id);
  };

  const handleVideoCheckboxClick = (event, video) => {
    event.stopPropagation();
    if (event.shiftKey) {
      event.preventDefault();
      window.getSelection?.()?.removeAllRanges?.();
      applyRangeSelection(video.id);
      return;
    }
    toggleVideoSelection(video.id);
    lastAnchorVideoIdRef.current = video.id;
  };

  const toggleFolderSelection = (folderVideos) => {
    const folderIds = folderVideos.map((video) => video.id);
    if (!folderIds.length) {
      return;
    }
    const allSelected = folderIds.every((id) => selectedVideoSet.has(id));
    setSelectedVideoIds((current) => {
      const nextSet = new Set(current);
      for (const id of folderIds) {
        if (allSelected) {
          nextSet.delete(id);
        } else {
          nextSet.add(id);
        }
      }
      return [...nextSet];
    });
    lastAnchorVideoIdRef.current = folderIds[folderIds.length - 1];
  };

  const selectFilteredVideos = () => {
    setSelectedVideoIds(filteredVideos.map((video) => video.id));
  };

  const submitCreateHeaderFolder = (event) => {
    event.preventDefault();
    const trimmed = newFolderName.trim();
    if (!trimmed) {
      return;
    }
    updateFolderState((current) => createSeriesFolder(current, trimmed, []));
    setNewFolderName("");
    setCreatingFolderOpen(false);
  };

  const submitBulkCreateFolder = (event) => {
    event.preventDefault();
    const trimmed = bulkNewFolderName.trim();
    if (!trimmed || selectedVideoIds.length === 0) {
      return;
    }
    updateFolderState((current) => createSeriesFolder(current, trimmed, selectedVideoIds));
    setBulkNewFolderName("");
    setBulkFolderMenuOpen(false);
    setSelectedVideoIds([]);
  };

  const submitRenameFolder = (folderId) => {
    const trimmed = editingFolderName.trim();
    if (trimmed) {
      updateFolderState((current) => renameSeriesFolder(current, folderId, trimmed));
    }
    setEditingFolderId(null);
    setEditingFolderName("");
  };

  const renderVideoRow = (video, index) => {
    const isActive = video.id === selectedVideo?.id && selectedContextType !== "series";
    const indexState = indexSnapshot?.seriesId === activeSeries?.id ? indexSnapshot.videoStates?.[video.id] : null;
    const selected = selectedVideoSet.has(video.id);
    return (
      <div
        key={video.id}
        role="button"
        tabIndex={0}
        title={getVideoMediaIdentifier(video) || undefined}
        className={`group/video motion-stagger relative z-10 flex cursor-pointer gap-3 rounded-xl px-2.5 py-2 text-left outline-none transition-colors duration-150 focus-visible:ring-2 focus-visible:ring-accent/30 ${
          isActive
            ? ""
            : selected
              ? "bg-accent/8 hover:bg-accent/12"
              : "hover:bg-soft/70"
        }`}
        style={{ "--stagger-index": index }}
        onClick={(event) => handleVideoRowClick(event, video)}
        onKeyDown={(event) => {
          if (event.key === "Enter" || event.key === " ") {
            event.preventDefault();
            onSelectVideo(activeSeries.id, video.id);
          }
        }}
      >
        {isActive && (
          <motion.div
            layoutId="library-bg"
            className="absolute inset-0 -z-10 rounded-xl border border-line bg-soft"
            transition={slideTransition}
          />
        )}
        <div className="relative h-[45px] w-[80px] shrink-0 overflow-hidden rounded-lg border border-line-soft">
          <WorkspaceCover url={video.coverUrl} seed={video.id} iconSize={15} className={!video.processed && (video.isLinked || video.status === "linked") ? "opacity-70 grayscale-[0.5]" : ""} />
          {formatDuration(video.durationSeconds) ? (
            <span className="absolute bottom-1 right-1 rounded bg-black/70 px-1 text-[10px] font-semibold tabular-nums leading-4 text-white">{formatDuration(video.durationSeconds)}</span>
          ) : null}
        </div>
        <div className="flex min-w-0 flex-1 flex-col gap-1">
          <span className={`line-clamp-2 text-sm font-medium leading-snug ${isActive ? "text-strong" : "text-body"}`}>
            {video.title}
          </span>
          {/* Only exceptions get a status line; a processed video is the normal case. */}
          <span className="flex min-w-0 flex-wrap items-center gap-x-2 gap-y-0.5 empty:hidden">
            <VideoBadge video={video} />
            <VideoIndexBadge
              state={indexState}
              rebuilding={indexRebuildPending || indexSnapshot?.status === "running"}
              onRebuild={rebuildIndex}
            />
          </span>
        </div>
        {!isPlayground ? (
          <button
            type="button"
            disabled={seriesHasActiveWork}
            onClick={(event) => handleVideoCheckboxClick(event, video)}
            title="多选（支持 Shift 连选、Ctrl/Cmd 加减选）"
            className={`-mr-1 inline-flex h-7 w-7 shrink-0 items-center justify-center self-start rounded-lg transition disabled:cursor-not-allowed disabled:opacity-50 ${selected
                ? "text-accent"
                : `text-faint hover:bg-surface hover:text-subtle ${selectedCount > 0 ? "" : "[@media(hover:hover)]:opacity-0 group-hover/video:opacity-100 group-focus-within/video:opacity-100"}`
              }`}
            aria-label={selected ? `取消选择 ${video.title}` : `选择 ${video.title}`}
          >
            {selected ? <CheckSquare size={16} /> : <Square size={16} />}
          </button>
        ) : null}
      </div>
    );
  };
  const seriesDeleteButton = getDeleteButtonState({
    isGeneratingSeries,
    isGeneratingSelectedVideo: false,
  });

  return (
    <section className="flex flex-col h-full w-full bg-transparent relative">

      {/* Sidebar Header */}
      <div className="p-5 pb-4 border-b border-line/80 flex-shrink-0">
        <div className="mb-3 flex items-center justify-between gap-2 pr-10 md:pr-0">
          <button
            type="button"
            className="-ml-2 inline-flex h-8 items-center gap-1.5 rounded-xl px-2 text-sm font-semibold text-subtle transition-colors hover:bg-soft hover:text-strong"
            onClick={onEnterLibraryHome}
          >
            <ArrowLeft size={16} />
            首页
          </button>
          <span className="truncate text-xs font-medium text-faint">
            {seriesKindLabel}
          </span>
        </div>
        <div className="mb-4 flex items-center gap-3">
          {!isPlayground && !isBilibiliInbox ? (
            <div className="h-10 w-[72px] shrink-0 overflow-hidden rounded-lg border border-line/80">
              <WorkspaceCover url={activeSeries?.videos.find((video) => video.coverUrl)?.coverUrl} seed={activeSeries?.id} iconSize={16} />
            </div>
          ) : null}
          <h2 className="min-w-0 text-base font-bold leading-snug text-body line-clamp-2">{activeSeries?.title ?? "未选择系列"}</h2>
        </div>
        {!isPlayground ? (
          <div className="mb-4 flex items-center gap-2">
            <button
              type="button"
              onClick={() => onAddSeriesVideo?.()}
              className="flex-1 inline-flex items-center justify-center gap-2 rounded-2xl border border-accent/40 bg-accent/8 px-3 py-2 text-xs font-semibold text-accent transition-colors hover:bg-accent/14 hover:border-accent/60"
            >
              <ArrowDown size={14} />
              添加视频
            </button>
            <WorkspaceOverflowMenu
              open={overflowOpen}
              onOpenChange={setOverflowOpen}
              placement="bottom"
              menuClassName="min-w-[152px]"
            >
                  <button
                    type="button"
                    onClick={() => {
                      setOverflowOpen(false);
                      setCreatingFolderOpen(true);
                    }}
                    className="flex w-full items-center gap-2 px-4 py-2.5 text-xs font-medium text-body hover:bg-muted"
                  >
                    <FolderPlus size={14} />
                    新建分组文件夹
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setOverflowOpen(false);
                      onRequestRenameSeries?.();
                    }}
                    className="flex w-full items-center gap-2 px-4 py-2.5 text-xs font-medium text-body hover:bg-muted"
                  >
                    <Pencil size={14} />
                    重命名系列
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setOverflowOpen(false);
                      setSeriesExportScope("all");
                      setSeriesExportOpen(true);
                    }}
                    className="flex w-full items-center gap-2 px-4 py-2.5 text-xs font-medium text-body hover:bg-muted"
                  >
                    <FileArchive size={14} />
                    批量导出
                  </button>
                  <button
                    type="button"
                    disabled={seriesDeleteButton.disabled}
                    onClick={() => {
                      setOverflowOpen(false);
                      onRequestDeleteSeries?.();
                    }}
                    className="flex w-full items-center gap-2 px-4 py-2.5 text-xs font-medium text-danger hover:bg-danger-subtle disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    <Trash2 size={14} />
                    {seriesDeleteButton.disabled ? seriesDeleteButton.label : "删除整个系列"}
                  </button>
            </WorkspaceOverflowMenu>
          </div>
        ) : onAddPlaygroundVideo ? (
          <div className="mb-4">
            <button
              type="button"
              onClick={onAddPlaygroundVideo}
              className="w-full inline-flex items-center justify-center gap-2 rounded-2xl border border-accent/40 bg-accent/8 px-4 py-3 text-sm font-semibold text-accent shadow-none transition-colors hover:bg-accent/14 hover:border-accent/60"
            >
              <ArrowDown size={16} strokeWidth={2.5} />
              添加 Playground 媒体
            </button>
          </div>
        ) : null}

        {!isPlayground && creatingFolderOpen ? (
          <form onSubmit={submitCreateHeaderFolder} className="mb-4 flex items-center gap-1.5 rounded-2xl border border-accent/35 bg-surface p-1.5">
            <FolderPlus size={14} className="ml-2 shrink-0 text-accent" aria-hidden="true" />
            <input
              type="text"
              autoFocus
              value={newFolderName}
              onChange={(event) => setNewFolderName(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  setCreatingFolderOpen(false);
                  setNewFolderName("");
                }
              }}
              placeholder="输入分组文件夹名称"
              className="min-w-0 flex-1 bg-transparent px-1.5 py-1 text-xs text-body outline-none placeholder:text-ghost"
            />
            <button
              type="submit"
              disabled={!newFolderName.trim()}
              className="rounded-xl bg-accent px-2.5 py-1 text-xs font-semibold text-on-accent transition hover:bg-accent/90 disabled:opacity-40"
            >
              创建
            </button>
            <button
              type="button"
              onClick={() => {
                setCreatingFolderOpen(false);
                setNewFolderName("");
              }}
              aria-label="取消创建文件夹"
              className="inline-flex h-7 w-7 items-center justify-center rounded-xl text-faint hover:bg-soft hover:text-body"
            >
              <X size={13} />
            </button>
          </form>
        ) : null}

        {!isPlayground ? (
          <div className="flex flex-col gap-4">
            <div className="relative">
              <Search size={14} className="pointer-events-none absolute left-4 top-1/2 -translate-y-1/2 text-faint" />
              <input
                type="text"
                value={filterText}
                onChange={(event) => setFilterText(event.target.value)}
                placeholder="搜索视频"
                className="w-full rounded-2xl border border-line/80 bg-surface px-10 py-2.5 pr-10 text-sm text-body outline-none transition-colors placeholder:text-ghost focus:border-accent/40"
              />
              {filterText ? (
                <button
                  type="button"
                  onClick={() => setFilterText("")}
                  className="absolute right-3 top-1/2 inline-flex h-7 w-7 -translate-y-1/2 items-center justify-center rounded-full text-faint transition-colors hover:bg-soft hover:text-body"
                  aria-label="清空搜索"
                  title="清空搜索"
                >
                  <X size={14} />
                </button>
              ) : null}
            </div>
            <div className="flex rounded-xl bg-soft p-1" role="group" aria-label="视频状态筛选">
              {[
                ["all", "全部", videos.length],
                ["generated", processingMode === "transcript" ? "已获取" : "已生成", generatedCount],
                ["pending", processingMode === "transcript" ? "未获取" : "未处理", pendingCount],
              ].map(([value, label, count]) => (
                <button
                  key={value}
                  type="button"
                  onClick={() => setStatusFilter(value)}
                  aria-pressed={statusFilter === value}
                  className={`relative flex-1 whitespace-nowrap rounded-lg px-2 py-1.5 text-xs font-semibold transition-all duration-200 ${statusFilter === value
                      ? "bg-surface text-strong shadow-sm"
                      : "text-faint hover:text-body"
                    }`}
                >
                  {label}
                  <span className={`ml-1 inline-flex min-w-[1.1rem] items-center justify-center rounded-full px-1 py-px text-xs font-bold leading-none ${statusFilter === value
                      ? "bg-accent/10 text-accent"
                      : "bg-softer/80 text-faint"
                    }`}>{count}</span>
                </button>
              ))}
            </div>
            {bulkDeleteResult ? (
              <div className="rounded-xl border border-line bg-muted px-3 py-2 text-xs leading-relaxed text-body">
                已删除 {bulkDeleteResult.deleted.length} 项{bulkDeleteResult.failed.length ? `，${bulkDeleteResult.failed.length} 项未删除。` : "。"}
                {bulkDeleteResult.failed.length ? (
                  <ul className="mt-1 list-disc pl-4">
                    {bulkDeleteResult.failed.map((item) => <li key={item.videoId}>{item.title}：{item.error}</li>)}
                  </ul>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}

      </div>

      {/* Video / Source List */}
      <div className="relative flex flex-1 flex-col overflow-y-auto" aria-label="视频列表">
        {indexRebuildError ? <p role="alert" className="px-4 pt-3 text-xs text-danger">{indexRebuildError}</p> : null}
        <div className={`flex flex-col gap-0.5 p-3 ${selectedCount > 0 ? "pb-20" : ""}`}>
          {showSeriesScope ? (
            <button
              type="button"
              onClick={onSelectSeriesContext}
              aria-pressed={selectedContextType === "series"}
              className={`relative z-10 mb-2 flex w-full items-center justify-between gap-2 rounded-xl border px-3.5 py-2.5 text-left outline-none transition-colors duration-200 focus-visible:ring-2 focus-visible:ring-accent/30 ${selectedContextType === "series"
                  ? "border-accent/25 bg-accent/10"
                  : "border-line-soft bg-surface hover:border-line hover:bg-soft"
                }`}
            >
              {/* Only the scope itself: the series title is already in the header above, and the
                  selected colour says it is the current scope (the "当前范围" pill repeated that). */}
              <span className={`inline-flex items-center gap-1.5 text-sm font-semibold ${selectedContextType === "series" ? "text-accent" : "text-body"}`}>
                <FolderKanban size={14} />
                整个系列
              </span>
              <span className="text-xs text-faint">{activeSeries?.videos?.length ?? 0} 个视频</span>
            </button>
          ) : null}

          {/* Names the second level, so the list does not read as a caption of the series row. No
              "click to switch" hint: small instruction text gets skipped; the rows themselves must look clickable. */}
          {showSeriesScope && (filteredVideos.length > 0 || folderGroups.length > 0) ? (
            <div className="mb-1 flex items-center justify-between gap-2 pl-2.5">
              <p className="text-xs font-semibold text-faint">单个视频</p>
              {videos.length > 1 ? (
                <WorkspaceProviderSelect
                  value={videoSort}
                  options={VIDEO_SORT_OPTIONS}
                  onChange={setVideoSort}
                  ariaLabel="视频列表排序"
                  hideGroupLabels
                  align="end"
                  triggerVariant="bare"
                  menuClassName="min-w-[8.5rem]"
                  className="shrink-0 [&>button]:gap-1 [&>button]:rounded-lg [&>button]:px-2 [&>button]:py-1 [&>button]:text-xs [&>button]:text-faint [&>button:hover]:text-body [&_svg]:h-3.5 [&_svg]:w-3.5"
                />
              ) : null}
            </div>
          ) : null}

          {folderGroups.map(({ folder, videos: folderVideos }) => {
            const folderSelectedCount = folderVideos.filter((video) => selectedVideoSet.has(video.id)).length;
            const folderAllSelected = folderVideos.length > 0 && folderSelectedCount === folderVideos.length;
            const folderSomeSelected = folderSelectedCount > 0 && !folderAllSelected;
            const pendingFolderVideoIds = folderVideos
              .filter((video) => !isVideoCompleteForMode(video))
              .map((video) => video.id);
            const isEditing = editingFolderId === folder.id;
            const menuOpen = openFolderMenuId === folder.id;
            return (
              <div key={folder.id} className="mb-1.5 rounded-2xl border border-line-soft/90 bg-surface/60">
                <div className="group/folder flex items-center gap-1 px-2 py-1.5">
                  <button
                    type="button"
                    onClick={() => updateFolderState((current) => toggleSeriesFolderCollapsed(current, folder.id))}
                    aria-expanded={!folder.collapsed}
                    aria-label={folder.collapsed ? `展开文件夹 ${folder.name}` : `折叠文件夹 ${folder.name}`}
                    className="inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-lg text-faint transition-colors hover:bg-soft hover:text-body"
                  >
                    {folder.collapsed ? <ChevronRight size={14} /> : <ChevronDown size={14} />}
                  </button>
                  {isEditing ? (
                    <form
                      onSubmit={(event) => {
                        event.preventDefault();
                        submitRenameFolder(folder.id);
                      }}
                      className="flex min-w-0 flex-1 items-center gap-1"
                    >
                      <input
                        type="text"
                        autoFocus
                        value={editingFolderName}
                        onChange={(event) => setEditingFolderName(event.target.value)}
                        onBlur={() => submitRenameFolder(folder.id)}
                        onKeyDown={(event) => {
                          if (event.key === "Escape") {
                            setEditingFolderId(null);
                            setEditingFolderName("");
                          }
                        }}
                        className="min-w-0 flex-1 rounded-lg border border-accent/40 bg-surface px-2 py-0.5 text-xs font-semibold text-strong outline-none"
                      />
                    </form>
                  ) : (
                    <button
                      type="button"
                      onClick={() => updateFolderState((current) => toggleSeriesFolderCollapsed(current, folder.id))}
                      className="flex min-w-0 flex-1 items-center gap-1.5 rounded-lg py-0.5 text-left transition-colors hover:text-strong"
                      title={folder.name}
                    >
                      {folder.collapsed ? (
                        <Folder size={14} className={`shrink-0 ${folderSelectedCount > 0 ? "text-accent" : "text-subtle"}`} />
                      ) : (
                        <FolderOpen size={14} className={`shrink-0 ${folderSelectedCount > 0 ? "text-accent" : "text-subtle"}`} />
                      )}
                      <span className="truncate text-xs font-semibold text-strong">{folder.name}</span>
                      <span className="shrink-0 text-[11px] tabular-nums text-faint">
                        {folderSelectedCount > 0 ? `${folderSelectedCount}/${folderVideos.length}` : folderVideos.length}
                      </span>
                    </button>
                  )}
                  <div className="flex shrink-0 items-center gap-0.5">
                    <WorkspaceOverflowMenu
                      open={menuOpen}
                      onOpenChange={(nextOpen) => setOpenFolderMenuId(nextOpen ? folder.id : null)}
                      placement="bottom"
                      label={`文件夹操作：${folder.name}`}
                      menuClassName="min-w-[168px]"
                      triggerClassName={`inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-faint transition hover:bg-soft hover:text-body ${menuOpen ? "opacity-100" : "[@media(hover:hover)]:opacity-0 group-hover/folder:opacity-100 group-focus-within/folder:opacity-100"}`}
                    >
                      {canGenerateSelected ? (
                        <button
                          type="button"
                          disabled={seriesHasActiveWork || isGeneratingSeries || pendingFolderVideoIds.length === 0}
                          onClick={() => {
                            setOpenFolderMenuId(null);
                            triggerGenerateSelected(pendingFolderVideoIds);
                          }}
                          className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-xs font-medium text-accent hover:bg-accent/10 disabled:cursor-not-allowed disabled:opacity-45"
                        >
                          {processingMode === "transcript" ? <Captions size={14} /> : <Sparkles size={14} />}
                          {pendingFolderVideoIds.length > 0
                            ? `${processingMode === "transcript" ? "获取此组字幕" : "处理此文件夹"} (${pendingFolderVideoIds.length})`
                            : "此文件夹已全部完成"}
                        </button>
                      ) : null}
                      <button
                        type="button"
                        disabled={seriesHasActiveWork || folderVideos.length === 0}
                        onClick={() => {
                          setOpenFolderMenuId(null);
                          toggleFolderSelection(folderVideos);
                        }}
                        className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-xs font-medium text-body hover:bg-muted disabled:cursor-not-allowed disabled:opacity-45"
                      >
                        {folderAllSelected ? <Square size={14} /> : <CheckSquare size={14} />}
                        {folderAllSelected ? "取消全选此文件夹" : "全选此文件夹"}
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setOpenFolderMenuId(null);
                          setEditingFolderId(folder.id);
                          setEditingFolderName(folder.name);
                        }}
                        className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-xs font-medium text-body hover:bg-muted"
                      >
                        <Pencil size={14} />
                        重命名文件夹
                      </button>
                      <button
                        type="button"
                        onClick={() => {
                          setOpenFolderMenuId(null);
                          updateFolderState((current) => dissolveSeriesFolder(current, folder.id));
                        }}
                        className="flex w-full items-center gap-2 rounded-xl px-3 py-2 text-left text-xs font-medium text-subtle hover:bg-muted hover:text-strong"
                        title="只解散分组文件夹，不会删除任何视频"
                      >
                        <FolderMinus size={14} />
                        解散文件夹（保留视频）
                      </button>
                    </WorkspaceOverflowMenu>
                    <button
                      type="button"
                      disabled={seriesHasActiveWork || folderVideos.length === 0}
                      onClick={(event) => {
                        event.stopPropagation();
                        toggleFolderSelection(folderVideos);
                      }}
                      title={folderAllSelected ? `取消全选「${folder.name}」内所有视频` : `全选「${folder.name}」内所有视频`}
                      aria-label={folderAllSelected ? `取消全选 ${folder.name}` : `全选 ${folder.name}`}
                      className={`inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg transition disabled:cursor-not-allowed disabled:opacity-40 ${
                        folderAllSelected || folderSomeSelected
                          ? "text-accent"
                          : "text-faint hover:bg-soft hover:text-subtle"
                      }`}
                    >
                      {folderAllSelected ? <CheckSquare size={16} /> : folderSomeSelected ? <MinusSquare size={16} /> : <Square size={16} />}
                    </button>
                  </div>
                </div>
                {!folder.collapsed ? (
                  <div className="flex flex-col gap-0.5 border-t border-line-soft/70 px-1.5 py-1">
                    {folderVideos.length > 0 ? (
                      folderVideos.map((video, index) => renderVideoRow(video, index))
                    ) : (
                      <p className="px-3 py-2 text-xs text-faint">暂无视频，勾选视频后可点击底栏“分组”移入</p>
                    )}
                  </div>
                ) : null}
              </div>
            );
          })}

          {folderGroups.length > 0 && ungroupedVideos.length > 0 ? (
            <p className="mb-1 mt-1 px-2.5 text-xs font-semibold text-faint">未分组</p>
          ) : null}

          {ungroupedVideos.map((video, index) => renderVideoRow(video, index))}

          {!isPlayground && filteredVideos.length === 0 ? (
            <div className="workspace-elevated-panel rounded-2xl border border-dashed border-line/80 px-4 py-8 text-center text-sm text-subtle">
              当前筛选条件下没有匹配的视频。
            </div>
          ) : null}
        </div>

        {/* Bulk action bar: mt-auto parks it at the bottom of a short list; sticky keeps it there while a long one scrolls. */}
        <AnimatePresence>
          {!isPlayground && selectedCount > 0 && (
            <motion.div
              initial={{ y: 16, opacity: 0 }}
              animate={{ y: 0, opacity: 1 }}
              exit={{ y: 16, opacity: 0 }}
              transition={{ type: "spring", stiffness: 400, damping: 28 }}
              className="sticky bottom-3 z-20 mx-3 mb-3 mt-auto"
            >
              <WorkspaceSelectionBar
                surface="raised"
                label="批量选择视频"
                selectedCount={selectedCount}
                selectAllDisabled={seriesHasActiveWork || filteredVideos.length === 0}
                onSelectAll={selectFilteredVideos}
                onClear={() => setSelectedVideoIds([])}
                extra={
                  <>
                    {canGenerateSelected ? (
                      <button
                        type="button"
                        disabled={seriesHasActiveWork || isGeneratingSeries || pendingSelectedVideoIds.length === 0}
                        onClick={() => triggerGenerateSelected(pendingSelectedVideoIds)}
                        className="inline-flex shrink-0 items-center gap-1.5 rounded-xl bg-accent/12 px-2.5 py-1.5 text-xs font-semibold text-accent transition-colors hover:bg-accent/20 disabled:cursor-not-allowed disabled:opacity-45"
                        title={
                          seriesHasActiveWork || isGeneratingSeries
                            ? activeWorkSummary || "系列中有任务正在处理"
                            : pendingSelectedVideoIds.length === 0
                              ? "所选视频均已处理"
                              : processingMode === "transcript"
                                ? `获取所选 ${pendingSelectedVideoIds.length} 个未获取视频的字幕`
                                : `处理所选 ${pendingSelectedVideoIds.length} 个未处理视频`
                        }
                        aria-label={processingMode === "transcript" ? "获取所选字幕" : "处理所选视频"}
                      >
                        {processingMode === "transcript" ? <Captions size={14} /> : <Sparkles size={14} />}
                        <span className="hidden @[21rem]:inline">{processingMode === "transcript" ? "字幕" : "处理"}</span>
                      </button>
                    ) : null}
                    <WorkspaceOverflowMenu
                      open={bulkFolderMenuOpen}
                      onOpenChange={(nextOpen) => {
                        setBulkFolderMenuOpen(nextOpen);
                        if (!nextOpen) setBulkNewFolderName("");
                      }}
                      placement="top"
                      label="将所选视频放入分组文件夹"
                      menuClassName="w-60 p-2"
                      triggerClassName="inline-flex shrink-0 items-center gap-1.5 rounded-xl px-2.5 py-1.5 text-xs font-semibold text-subtle transition-colors hover:bg-surface hover:text-strong hover:shadow-sm"
                      triggerContent={
                        <>
                          <FolderPlus size={14} aria-hidden="true" />
                          <span className="hidden @[22rem]:inline">分组</span>
                        </>
                      }
                    >
                      <form onSubmit={submitBulkCreateFolder} className="mb-1.5 flex items-center gap-1">
                        <input
                          type="text"
                          value={bulkNewFolderName}
                          onChange={(event) => setBulkNewFolderName(event.target.value)}
                          placeholder="新建文件夹名称…"
                          className="min-w-0 flex-1 rounded-xl border border-line bg-surface px-2.5 py-1.5 text-xs text-body outline-none focus:border-accent/50"
                        />
                        <button
                          type="submit"
                          disabled={!bulkNewFolderName.trim()}
                          className="shrink-0 rounded-xl bg-accent px-2.5 py-1.5 text-xs font-semibold text-on-accent transition hover:bg-accent/90 disabled:opacity-40"
                        >
                          新建
                        </button>
                      </form>
                      {folderState.folders.length > 0 ? (
                        <div className="max-h-40 space-y-0.5 overflow-y-auto border-t border-line-soft pt-1.5">
                          <p className="px-2 py-0.5 text-[11px] font-semibold text-faint">移入已有文件夹</p>
                          {folderState.folders.map((folder) => (
                            <button
                              key={folder.id}
                              type="button"
                              onClick={() => {
                                updateFolderState((current) => assignVideosToSeriesFolder(current, folder.id, selectedVideoIds));
                                setBulkFolderMenuOpen(false);
                                setSelectedVideoIds([]);
                              }}
                              className="flex w-full items-center gap-2 rounded-xl px-2.5 py-1.5 text-left text-xs font-medium text-body transition hover:bg-muted hover:text-strong"
                            >
                              <Folder size={13} className="shrink-0 text-subtle" />
                              <span className="truncate">{folder.name}</span>
                            </button>
                          ))}
                        </div>
                      ) : null}
                      {selectedHasFolderAssignment ? (
                        <div className="mt-1.5 border-t border-line-soft pt-1.5">
                          <button
                            type="button"
                            onClick={() => {
                              updateFolderState((current) => assignVideosToSeriesFolder(current, null, selectedVideoIds));
                              setBulkFolderMenuOpen(false);
                              setSelectedVideoIds([]);
                            }}
                            className="flex w-full items-center gap-2 rounded-xl px-2.5 py-1.5 text-left text-xs font-medium text-subtle transition hover:bg-muted hover:text-strong"
                          >
                            <FolderMinus size={13} className="shrink-0" />
                            移出当前文件夹
                          </button>
                        </div>
                      ) : null}
                    </WorkspaceOverflowMenu>
                    <button
                      type="button"
                      disabled={seriesHasActiveWork}
                      onClick={() => onRequestBulkDelete?.(selectedVideoIds)}
                      className="inline-flex shrink-0 items-center gap-1.5 rounded-xl bg-danger-subtle px-2.5 py-1.5 text-xs font-semibold text-danger transition-colors hover:bg-danger/15 disabled:cursor-not-allowed disabled:opacity-50"
                      title={seriesHasActiveWork ? activeWorkSummary || "系列中有任务正在处理，暂不能批量删除" : "删除所选视频"}
                      aria-label="删除所选视频"
                    >
                      <Trash2 size={14} />
                      <span className="hidden @[21rem]:inline">删除</span>
                    </button>
                  </>
                }
              />
              {seriesHasActiveWork ? (
                <p className="mt-1.5 px-2 text-xs leading-relaxed text-warning">{activeWorkSummary || "系列中有任务正在处理，暂不能批量操作。"}</p>
              ) : null}
            </motion.div>
          )}
        </AnimatePresence>
      </div>

      <PanelFooter
        allowSourceRegeneration={allowSourceRegeneration}
        summaryStyleInFooter={summaryStyleInFooter}
        selectedContextType={selectedContextType}
        selectedVideo={selectedVideo}
        isGeneratingSelectedVideo={isGeneratingSelectedVideo}
        isGeneratingSeries={isGeneratingSeries}
        seriesGenerationQueue={seriesGenerationQueue}
        downloadingVideoKey={downloadingVideoKey}
        activeSeries={activeSeries}
        currentAsrModel={currentAsrModel}
        ragModels={ragModels}
        downloadProgress={downloadProgress}
        downloadError={downloadError}
        downloadErrorKey={downloadErrorKey}
        onGenerateVideo={onGenerateVideo}
        onProcessLinkedVideo={onProcessLinkedVideo}
        onRelinkVideo={onRelinkVideo}
        onGenerateSeries={onGenerateSeries}
        onCancelGeneration={onCancelGeneration}
        onDownloadVideo={onDownloadVideo}
        onAddPlaygroundVideo={onAddPlaygroundVideo}
        onRequestRenameCurrentVideo={onRequestRenameCurrentVideo}
        onRequestDeleteCurrentVideo={onRequestDeleteCurrentVideo}
        onOpenSettings={onOpenSettings}
        processingMode={processingMode}
        onChangeProcessingMode={onChangeProcessingMode}
      />
      <SeriesExportPanel
        open={seriesExportOpen}
        seriesId={activeSeries?.id}
        selectedVideoIds={selectedVideoIds}
        videoCount={videos.length}
        scope={seriesExportScope}
        onScopeChange={setSeriesExportScope}
        onClose={() => setSeriesExportOpen(false)}
      />
    </section>
  );
}

function SeriesExportPanel({ open, seriesId, selectedVideoIds, videoCount, scope, onScopeChange, onClose }) {
  const {api}=useWorkspaceRuntime();
  const selectedCount = selectedVideoIds.length;
  const selectedAvailable = selectedCount > 0;
  const useSelected = scope === "selected" && selectedAvailable;
  const query = useSelected
    ? `?video_ids=${encodeURIComponent(selectedVideoIds.join(","))}`
    : "";
  const actions = [
    ["mixed", "AI 概括混合包", "Markdown · 概括、要点与逐字稿", Sparkles, "AI 概括"],
    ["knowledge-cards", "知识卡片", "Markdown · 逐条知识卡片", LayoutGrid, "知识卡片"],
    ["mindmaps", "思维导图", "Markdown · 章节层级导图", Network, "思维导图"],
    ["srt", "SRT 字幕", "SRT · 标准字幕，可直接导入播放器", Captions, "字幕"],
  ];
  // 打开面板或换范围时问后端每类能导出几个；统计失败时按钮照常可点，由后端兜底报错。
  const [availability, setAvailability] = useState({ status: "idle", kinds: null });
  const [confirmKind, setConfirmKind] = useState(null);
  useEffect(() => {
    if (!open || !seriesId) return undefined;
    let cancelled = false;
    setAvailability({ status: "loading", kinds: null });
    setConfirmKind(null);
    api.fetchJson(`/api/series/${encodeURIComponent(seriesId)}/exports/availability${query}`)
      .then((data) => { if (!cancelled) setAvailability({ status: "ready", kinds: data?.kinds ?? null }); })
      .catch(() => { if (!cancelled) setAvailability({ status: "error", kinds: null }); });
    return () => { cancelled = true; };
  }, [api, open, seriesId, query]);
  const exportHref = (kind) => api.resourceUrl(`/api/series/${encodeURIComponent(seriesId)}/exports/${kind}.zip${query}`);
  if (typeof document === "undefined") {
    return null;
  }
  return createPortal(
    <AnimatePresence>
      {open ? (
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.2 }}
          className="fixed inset-0 z-[70] flex items-end justify-center bg-black/20 p-4 backdrop-blur-md sm:items-center sm:p-8"
          onClick={onClose}
        >
          <motion.div
            role="dialog"
            aria-modal="true"
            aria-labelledby="series-export-title"
            initial={{ opacity: 0, y: 24, scale: 0.98 }}
            animate={{ opacity: 1, y: 0, scale: 1 }}
            exit={{ opacity: 0, y: 16, scale: 0.98 }}
            transition={{ type: "spring", stiffness: 360, damping: 28 }}
            onClick={(event) => event.stopPropagation()}
            className="max-h-[85dvh] w-full max-w-lg overflow-y-auto overscroll-contain rounded-3xl border border-line bg-surface p-5 shadow-2xl sm:p-6"
          >
            <div className="flex items-start justify-between gap-4">
              <div className="min-w-0">
                <h3 id="series-export-title" className="mt-1 text-xl font-bold tracking-tight text-strong">批量导出</h3>
                <p className="mt-1.5 text-sm leading-relaxed text-faint">选好范围后，点击内容包即可开始下载。</p>
              </div>
              <button
                type="button"
                onClick={onClose}
                className="inline-flex h-9 w-9 shrink-0 items-center justify-center rounded-lg text-faint transition-colors hover:bg-soft hover:text-subtle focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent"
                aria-label="关闭批量导出"
              >
                <X size={17} />
              </button>
            </div>

            <section className="mt-6">
              <p className="text-xs font-bold uppercase tracking-[0.14em] text-faint">导出范围</p>
              <div className="mt-2.5 grid grid-cols-2 gap-2.5">
                <ScopeOption
                  selected={scope === "all"}
                  onSelect={() => onScopeChange("all")}
                  label="全部视频"
                  hint={videoCount ? `${videoCount} 个` : null}
                />
                <ScopeOption
                  selected={useSelected}
                  disabled={!selectedAvailable}
                  onSelect={() => onScopeChange("selected")}
                  label="已选视频"
                  hint={selectedAvailable ? `${selectedCount} 个` : null}
                />
              </div>
              {!selectedAvailable ? (
                <p className="mt-2.5 text-xs leading-relaxed text-faint">
                  想按选中项导出，先在左侧列表勾选视频。
                </p>
              ) : null}
            </section>

            <section className="mt-6">
              <p className="text-xs font-bold uppercase tracking-[0.14em] text-faint">导出内容</p>
              <div className="mt-2.5 flex flex-col gap-2.5">
                {actions.map(([kind, label, meta, Icon, noun]) => (
                  <SeriesExportAction
                    key={kind}
                    label={label}
                    meta={meta}
                    Icon={Icon}
                    noun={noun}
                    href={exportHref(kind)}
                    loading={availability.status === "loading"}
                    info={availability.kinds?.[kind] ?? null}
                    confirming={confirmKind === kind}
                    onConfirm={() => setConfirmKind(kind)}
                    onCancelConfirm={() => setConfirmKind(null)}
                    onDownload={onClose}
                  />
                ))}
              </div>
            </section>
          </motion.div>
        </motion.div>
      ) : null}
    </AnimatePresence>,
    document.body,
  );
}

const SERIES_EXPORT_ACTION_CLASS = "group flex w-full items-center gap-3 rounded-2xl border px-3.5 py-2.5 text-left transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent";
const SERIES_EXPORT_MISSING_PREVIEW = 5;

function SeriesExportAction({ label, meta, Icon, noun, href, loading, info, confirming, onConfirm, onCancelConfirm, onDownload }) {
  const available = info?.available ?? null;
  const total = info?.total ?? null;
  const missing = info?.missing ?? [];
  const empty = !loading && available === 0;
  const partial = !loading && available > 0 && missing.length > 0;
  const countText = loading ? null : info ? `${available}/${total}` : null;
  const body = (
    <>
      <span className={`flex h-9 w-9 shrink-0 items-center justify-center rounded-xl ${empty ? "bg-muted text-faint" : "bg-accent/8 text-accent"}`}>
        <Icon size={17} />
      </span>
      <span className="min-w-0 flex-1">
        <span className={`block truncate text-sm font-semibold ${empty ? "text-faint" : "text-body"}`}>{label}</span>
        <span className="mt-0.5 block truncate text-xs text-faint">
          {empty ? `这些视频都还没有${noun}，暂时无法导出` : meta}
        </span>
      </span>
      {countText ? <span className="shrink-0 text-xs tabular-nums text-faint">{countText}</span> : null}
      {loading
        ? <LoaderCircle size={16} className="shrink-0 animate-spin text-faint" />
        : <Download size={16} className={`shrink-0 transition-colors ${empty ? "text-faint" : "text-faint group-hover:text-accent"}`} />}
    </>
  );
  const activeClass = "border-line bg-surface hover:border-accent/40 hover:bg-accent/5 dark:hover:border-accent/40 dark:hover:bg-accent/10";
  if (loading || empty) {
    return (
      <button type="button" disabled className={`${SERIES_EXPORT_ACTION_CLASS} cursor-not-allowed border-dashed border-line bg-muted`}>
        {body}
      </button>
    );
  }
  if (!partial) {
    return (
      <a href={href} download onClick={onDownload} className={`${SERIES_EXPORT_ACTION_CLASS} ${activeClass}`}>
        {body}
      </a>
    );
  }
  const preview = missing.slice(0, SERIES_EXPORT_MISSING_PREVIEW);
  return (
    <div className={`rounded-2xl ${confirming ? "border border-warning-border bg-warning-subtle" : ""}`}>
      <button
        type="button"
        aria-expanded={confirming}
        onClick={confirming ? onCancelConfirm : onConfirm}
        className={`${SERIES_EXPORT_ACTION_CLASS} ${confirming ? "border-transparent" : activeClass}`}
      >
        {body}
      </button>
      {confirming ? (
        <div className="px-3.5 pb-3">
          <p className="flex items-start gap-1.5 text-xs leading-relaxed text-body">
            <AlertTriangle size={14} className="mt-0.5 shrink-0 text-warning" />
            <span>{total} 个视频里有 {missing.length} 个还没有{noun}，导出时会跳过：</span>
          </p>
          <ul className="mt-1.5 space-y-0.5 pl-5 text-xs text-subtle">
            {preview.map((video) => <li key={video.id} className="truncate">{video.title || video.id}</li>)}
            {missing.length > preview.length ? <li>等 {missing.length} 个</li> : null}
          </ul>
          <div className="mt-3 flex justify-end gap-2">
            <button
              type="button"
              onClick={onCancelConfirm}
              className="rounded-xl px-3 py-1.5 text-xs font-semibold text-subtle transition-colors hover:bg-soft"
            >
              取消
            </button>
            <a
              href={href}
              download
              onClick={onDownload}
              className="rounded-xl border border-accent/40 px-3 py-1.5 text-xs font-semibold text-accent transition-colors hover:bg-accent/8"
            >
              导出其余 {available} 个
            </a>
          </div>
        </div>
      ) : null}
    </div>
  );
}

function ScopeOption({ selected, disabled = false, onSelect, label, hint }) {
  const stateClass = disabled
    ? "cursor-not-allowed border-dashed border-line bg-muted"
    : selected
      ? "border-accent/50 bg-accent/8"
      : "border-line bg-surface hover:border-line-strong hover:bg-muted";

  return (
    <button
      type="button"
      aria-pressed={selected}
      disabled={disabled}
      onClick={onSelect}
      className={`flex items-center gap-2.5 rounded-xl border px-3 py-2.5 text-left transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-accent ${stateClass}`}
    >
      <span
        aria-hidden="true"
        className={`flex h-4 w-4 shrink-0 items-center justify-center rounded-full border ${selected && !disabled ? "border-accent" : "border-line-strong"}`}
      >
        {selected && !disabled ? <span className="h-2 w-2 rounded-full bg-accent" /> : null}
      </span>
      <span className={`min-w-0 flex-1 truncate text-sm font-semibold ${disabled ? "text-faint" : "text-body"}`}>
        {label}
      </span>
      {hint ? (
        <span className="shrink-0 text-xs tabular-nums text-faint">{hint}</span>
      ) : null}
    </button>
  );
}
