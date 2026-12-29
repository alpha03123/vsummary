import { memo, useEffect, useMemo, useState } from "react";
import { ArrowRight, ChevronDown } from "lucide-react";

import { useWorkspaceRuntime } from "../../../runtime/WorkspaceProvider";
import { sortVideos } from "../sortVideos";
import { WorkspaceOverviewContent } from "./WorkspaceOverviewContent";
import { SeriesDigest } from "./SeriesDigest";
import { WorkspaceStateBlock } from "../shared/WorkspaceStateBlock";
import { WorkspaceVideoScopePicker } from "../shared/WorkspaceVideoScopePicker";

const SeriesOverviewContent = memo(WorkspaceOverviewContent);

function Episode({ preview, seriesId, video, ui, expanded, onToggle, onOpen, citationFocus }) {
  const { api } = useWorkspaceRuntime();
  const [result, setResult] = useState(null);
  const { id, processed } = video;
  const updatedAt = video.summaryVersion ?? video.updatedAt;
  const current = result?.updatedAt === updatedAt ? result : null;

  useEffect(() => {
    if (!processed || !expanded || current) return;
    const controller = new AbortController();
    const { signal } = controller;
    api.loadVideoSummary(seriesId, id, signal).then((summary) => {
      if (!signal.aborted) setResult({ summary, updatedAt });
    }).catch((error) => {
      if (!signal.aborted) setResult({ error: error.message || "读取视频概括失败", updatedAt });
    });
    return () => controller.abort();
  }, [api, seriesId, id, updatedAt, processed, expanded, current]);

  useEffect(() => {
    if (citationFocus && expanded) {
      document.getElementById(`series-overview-${id}`)?.scrollIntoView?.({ block: "start" });
    }
  }, [citationFocus, expanded, id]);

  return (
    <section id={`series-overview-${id}`} style={{ "--content-sticky-top": "3.5rem" }}
      className={expanded ? "border-b border-line pb-8" : "max-w-3xl border-b border-line/70"}>
      <div className={`flex justify-between gap-2 ${expanded ? "sticky top-0 z-30 h-14 items-center border-b border-line bg-surface" : "items-start"}`}>
        <h3 className="min-w-0 flex-1">
          <button type="button" disabled={!processed} aria-expanded={expanded} onClick={onToggle}
            className="flex w-full items-start gap-2 py-4 text-left text-strong enabled:hover:text-accent">
            {processed && <ChevronDown size={16} className={`mt-1 shrink-0 text-faint transition-transform ${expanded ? "" : "-rotate-90"}`} />}
            <span className="min-w-0 flex-1">
              <span className={`font-semibold ${expanded ? "block truncate" : "line-clamp-2"}`}>{video.title}</span>
              {!expanded && (preview?.text || video.coreProblem || !processed) && (
                <span className="mt-1 line-clamp-3 text-sm leading-relaxed text-subtle">
                  {processed ? (preview?.text || video.coreProblem) : "尚未生成 AI 概括"}
                </span>
              )}
            </span>
          </button>
        </h3>
        <button type="button" onClick={onOpen} aria-label={processed ? "进入视频概括" : "去生成概括"}
          className={`${expanded ? "" : "mt-3.5"} inline-flex shrink-0 items-center gap-1 rounded-xl px-2 py-1.5 text-xs font-medium text-subtle hover:bg-soft hover:text-accent`}>
          <span className={processed ? "hidden @[480px]:inline" : ""}>{processed ? "进入视频概括" : "去生成概括"}</span><ArrowRight size={14} />
        </button>
      </div>
      {!expanded && preview?.images?.length > 0 && (
        <div className="mb-5 ml-6 grid max-w-md grid-cols-2 gap-3">
          {preview.images.map((src, i) => <button type="button" key={src + i} onClick={onOpen} aria-label={`打开 ${video.title}，关键画面 ${i + 1}`}
            className="overflow-hidden rounded-xl border border-line bg-soft transition-colors hover:border-accent/50">
            <img loading="lazy" className="aspect-video w-full object-cover" src={api.resourceUrl(src)} alt="" />
          </button>)}
        </div>
      )}
      {expanded && <div className="pt-6">
        {current?.error ? (
          <WorkspaceStateBlock title={video.title} description={current.error}
            actionLabel="重新读取概括" onAction={() => setResult(null)} />
        ) : current?.summary ? (
          <SeriesOverviewContent ui={ui} summary={current.summary} citationFocus={citationFocus}
            sectionHeadingLevel={3} contentScopeId={id} />
        ) : <WorkspaceStateBlock title="正在读取视频概括" loading />}
      </div>}
    </section>
  );
}

export function WorkspaceSeriesOverviewView({ activeSeries, ui, citationFocus, onOpenVideoOverview }) {
  const { host } = useWorkspaceRuntime();
  const [previews, setPreviews] = useState(null);
  const [scope, setScope] = useState("all");
  const [expanded, setExpanded] = useState(new Set());
  const videos = useMemo(() => sortVideos(activeSeries.videos, "episode"), [activeSeries.videos]);
  const selected = videos.find((video) => video.id === scope);

  function selectVideo(id) {
    setScope(id);
    if (id !== "all") setExpanded((current) => new Set(current).add(id));
  }

  useEffect(() => {
    if (citationFocus?.videoId) selectVideo(citationFocus.videoId);
  }, [citationFocus]);

  function toggle(id) {
    setExpanded((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  if (!videos.length) {
    return <WorkspaceStateBlock title="系列暂无视频" description="添加视频后可在这里阅读系列概括。" dashed />;
  }

  return (
    <div style={{ "--content-sticky-gap": "1rem" }} className="ml-auto w-full max-w-[calc(48rem+11rem+10rem)] pb-24">
      {host.features?.seriesDigest && <SeriesDigest key={activeSeries.id} series={activeSeries} onPreviews={setPreviews} onOpenVideo={onOpenVideoOverview} />}
      <div className="relative z-40 mt-8 flex max-w-3xl flex-wrap items-center justify-between gap-3 border-b border-line pb-3">
        <h2 className="text-base font-bold text-strong">各集概括</h2>
        <WorkspaceVideoScopePicker videos={videos} value={selected?.id ?? "all"} onChange={selectVideo} />
      </div>
      {(selected ? [selected] : videos).map((video) => (
        <Episode preview={video.processed ? previews?.[video.id] : null} key={video.id} seriesId={activeSeries.id} video={video} ui={ui}
          expanded={video.processed && expanded.has(video.id)} onToggle={() => toggle(video.id)}
          onOpen={() => onOpenVideoOverview?.(video.id)}
          citationFocus={citationFocus?.videoId === video.id ? citationFocus : null} />
      ))}
    </div>
  );
}
