import { memo, useEffect, useRef, useState } from "react";
import { inView } from "framer-motion";
import { ExternalLink, Sparkles } from "lucide-react";

import { useWorkspaceRuntime } from "../../../runtime/WorkspaceProvider";
import { findContentScrollContainer } from "../shared/WorkspaceContentOutline";
import { WorkspaceOverviewContent } from "./WorkspaceOverviewContent";
import { WorkspaceStateBlock } from "../shared/WorkspaceStateBlock";
import { WorkspaceVideoScopePicker } from "../shared/WorkspaceVideoScopePicker";

const SeriesOverviewContent = memo(WorkspaceOverviewContent);

export function WorkspaceSeriesOverviewView({
  activeSeries,
  ui,
  citationFocus,
  onOpenVideoOverview,
}) {
  const { api } = useWorkspaceRuntime();
  const [selectedVideoId, setSelectedVideoId] = useState(citationFocus?.videoId ?? "all");
  const [results, setResults] = useState(new Map());
  const nextRef = useRef(null);
  const seriesVideos = activeSeries.videos;
  const selected = seriesVideos.find((video) => video.id === selectedVideoId);
  const showingAll = !selected;
  const videos = selected ? [selected] : seriesVideos;

  // Stop at the first missing summary. Its position in the reading pane determines
  // when to fetch it, so a long chapter never queues the rest of the series.
  const nextIndex = videos.findIndex((video) =>
    video.processed && (!results.has(video.id) || results.get(video.id).updatedAt !== video.updatedAt)
  );
  const visibleVideos = nextIndex < 0 ? videos : videos.slice(0, nextIndex);
  const nextId = videos[nextIndex]?.id;
  const updatedAt = videos[nextIndex]?.updatedAt;
  const seriesId = activeSeries.id;
  const first = nextIndex === 0;

  function retryVideo(videoId) {
    setResults((current) => {
      const next = new Map(current);
      next.delete(videoId);
      return next;
    });
  }

  useEffect(() => {
    if (!nextId) return;
    const controller = new AbortController();
    const { signal } = controller;

    async function load() {
      let result;
      try {
        const summary = await api.loadVideoSummary(seriesId, nextId, signal);
        result = { summary, updatedAt };
      } catch (error) {
        if (signal.aborted) return;
        result = { error: error.message || "读取视频概括失败", updatedAt };
      }
      if (!signal.aborted) {
        setResults((current) => new Map(current).set(nextId, result));
      }
    }

    const target = nextRef.current;
    let disconnect;
    if (first) {
      load();
    } else {
      disconnect = inView(target, () => { load(); }, {
        root: findContentScrollContainer(target),
        margin: "0px 0px 50% 0px",
      });
    }
    return () => {
      disconnect?.();
      controller.abort();
    };
  }, [api, seriesId, nextId, updatedAt, first]);

  useEffect(() => {
    if (!citationFocus?.videoId) {
      return;
    }
    setSelectedVideoId(citationFocus.videoId);
  }, [citationFocus]);

  useEffect(() => {
    if (!citationFocus?.videoId || nextId || selectedVideoId !== citationFocus.videoId) {
      return;
    }
    document.getElementById(`series-overview-${citationFocus.videoId}`)?.scrollIntoView?.({
      behavior: "smooth",
      block: "center",
    });
  }, [citationFocus, nextId, selectedVideoId]);

  if (!seriesVideos.length) {
    return (
      <WorkspaceStateBlock
        title="系列暂无视频"
        description="汇总系列内各视频的 AI 概括。"
        dashed
      />
    );
  }

  return (
    // Same width and right alignment as WorkspaceContentOutline's two-column grid (48rem text + outline + gap),
    // so each video's summary gets the single-video width instead of being squeezed into max-w-3xl.
    // The reading pane removes its top padding for this view (so the sticky title meets the panel header);
    // --content-sticky-gap gives the desktop outline that space back.
    <div style={{ "--content-sticky-gap": "1rem" }} className="ml-auto flex w-full max-w-[calc(48rem+11rem+10rem)] flex-col gap-8 pb-24">
      {/* z-40 keeps the scope dropdown above the sticky z-30 video titles below. */}
      <div className="relative z-40 flex border-b border-line/80 pb-5">
        <WorkspaceVideoScopePicker
          videos={seriesVideos}
          value={selected?.id ?? "all"}
          onChange={setSelectedVideoId}
        />
      </div>

      {visibleVideos.map((video) => {
        const result = video.processed ? results.get(video.id) : null;
        if (result?.error) {
          return (
            <WorkspaceStateBlock
              key={video.id}
              title={video.title}
              description={result.error}
              actionLabel="重新读取概括"
              onAction={() => retryVideo(video.id)}
            />
          );
        }
        const summary = result?.summary;

        if (!summary) {
          return (
            <article
              id={`series-overview-${video.id}`}
              key={video.id}
              className="workspace-muted-panel flex flex-wrap items-center justify-between gap-3 rounded-2xl border px-5 py-4"
            >
              <div className="min-w-0">
                <h2 className="truncate text-base font-bold text-strong">{video.title}</h2>
                <p className="mt-1 text-sm text-subtle">尚未生成 AI 概括</p>
              </div>
              <button
                type="button"
                onClick={() => onOpenVideoOverview?.(video.id)}
                className="inline-flex shrink-0 items-center gap-2 rounded-xl border border-accent/25 bg-accent/5 px-3 py-2 text-sm font-semibold text-accent transition-colors hover:bg-accent/10"
              >
                <Sparkles size={15} aria-hidden="true" />
                去生成概括
              </button>
            </article>
          );
        }

        const title = summary.title ?? video.title;

        return (
          <section
            id={`series-overview-${video.id}`}
            key={video.id}
            // The sticky title below is h-14; the outline and chapter jumps offset by it.
            style={showingAll ? { "--content-sticky-top": "3.5rem" } : undefined}
            className={`flex flex-col gap-6 border-b border-line/80 pb-10 last:border-b-0 ${
              citationFocus?.videoId === video.id ? "rounded-2xl ring-2 ring-accent/20" : ""
            }`}
          >
            <div
              className={`flex items-center justify-between gap-4 ${
                showingAll
                  ? "sticky top-0 z-30 h-14 border-b border-line/70 bg-surface"
                  : ""
              }`}
            >
              <h2 className="min-w-0 truncate text-xl font-bold text-strong">{title}</h2>
              <button
                type="button"
                onClick={() => onOpenVideoOverview?.(video.id)}
                className="inline-flex shrink-0 items-center gap-1.5 rounded-xl px-2.5 py-1.5 text-sm font-medium text-subtle transition-colors hover:bg-soft hover:text-strong"
              >
                进入视频概括
                <ExternalLink size={14} aria-hidden="true" />
              </button>
            </div>
            <SeriesOverviewContent
              ui={ui}
              summary={summary}
              citationFocus={citationFocus?.videoId === video.id ? citationFocus : null}
              sectionHeadingLevel={3}
              contentScopeId={video.id}
            />
          </section>
        );
      })}
      {nextId ? (
        <div ref={nextRef}>
          <WorkspaceStateBlock title={videos[nextIndex].title} description="正在读取视频概括" />
        </div>
      ) : null}
    </div>
  );
}
