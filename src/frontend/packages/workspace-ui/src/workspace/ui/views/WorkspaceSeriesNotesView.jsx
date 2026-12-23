import { useEffect, useState } from "react";
import { ExternalLink } from "lucide-react";

import { useWorkspaceRuntime } from "../../../runtime/WorkspaceProvider";
import { WorkspaceMarkdownMessage } from "../shared/WorkspaceMarkdownMessage";
import { WorkspaceStateBlock } from "../shared/WorkspaceStateBlock";
import { WorkspaceVideoScopePicker } from "../shared/WorkspaceVideoScopePicker";
import { formatNoteTimestamp } from "./WorkspaceNotesView";

/**
 * Read-only roll-up of the manual notes written under each video of a series.
 * Editing stays in the single-video notes panel; each section links back to it.
 */
export function WorkspaceSeriesNotesView({ activeSeries, onOpenVideoNotes, onSeek }) {
  const { api } = useWorkspaceRuntime();
  const seriesId = activeSeries?.id;
  const [state, setState] = useState({ seriesId: null, notesByVideoId: {}, loading: true, error: "" });
  const [selectedVideoId, setSelectedVideoId] = useState("all");

  useEffect(() => {
    if (!seriesId) {
      return undefined;
    }
    let cancelled = false;
    setState({ seriesId, notesByVideoId: {}, loading: true, error: "" });
    setSelectedVideoId("all");
    api.loadSeriesNotes(seriesId)
      .then((videos) => {
        if (cancelled) return;
        setState({
          seriesId,
          notesByVideoId: Object.fromEntries(videos.map((item) => [item.videoId, item.notes])),
          loading: false,
          error: "",
        });
      })
      .catch((error) => {
        if (cancelled) return;
        setState({ seriesId, notesByVideoId: {}, loading: false, error: error?.message || "读取笔记失败。" });
      });
    return () => {
      cancelled = true;
    };
  }, [api, seriesId]);

  if (state.loading || state.seriesId !== seriesId) {
    return <WorkspaceStateBlock title="正在读取笔记" loading />;
  }
  if (state.error) {
    return <WorkspaceStateBlock title="读取笔记失败" description={state.error} dashed />;
  }

  // Series order comes from the sidebar list; only videos that have notes are shown.
  const videosWithNotes = (activeSeries?.videos ?? []).filter((video) => state.notesByVideoId[video.id]?.length);
  if (!videosWithNotes.length) {
    return (
      <WorkspaceStateBlock
        title="暂无笔记"
        description="在单个视频的「我的笔记」里记录后，会汇总到这里。"
        dashed
      />
    );
  }

  const showingAll = selectedVideoId === "all" || !videosWithNotes.some((video) => video.id === selectedVideoId);
  const visibleVideos = showingAll ? videosWithNotes : videosWithNotes.filter((video) => video.id === selectedVideoId);

  return (
    <div className="mx-auto flex w-full max-w-3xl flex-col gap-8 pb-24">
      {/* z-40 keeps the scope dropdown above the sticky z-30 video titles below. */}
      <div className="relative z-40 flex border-b border-line/80 pb-5">
        <WorkspaceVideoScopePicker
          videos={videosWithNotes}
          value={showingAll ? "all" : selectedVideoId}
          onChange={setSelectedVideoId}
          allLabel="全部视频的笔记"
        />
      </div>

      {visibleVideos.map((video) => (
        <section key={video.id} className="flex flex-col gap-4 border-b border-line/80 pb-10 last:border-b-0">
          <div
            className={`flex items-center justify-between gap-4 ${
              showingAll ? "sticky top-0 z-30 h-14 border-b border-line/70 bg-surface/85 backdrop-blur" : ""
            }`}
          >
            <h2 className="min-w-0 truncate text-xl font-bold text-strong">{video.title}</h2>
            <button
              type="button"
              onClick={() => onOpenVideoNotes?.(video.id)}
              className="inline-flex shrink-0 items-center gap-1.5 rounded-xl px-2.5 py-1.5 text-sm font-medium text-subtle transition-colors hover:bg-soft hover:text-strong"
            >
              进入视频笔记
              <ExternalLink size={14} aria-hidden="true" />
            </button>
          </div>
          {state.notesByVideoId[video.id].map((note) => (
            <article key={note.id} className="rounded-2xl border border-line/60 bg-surface p-5">
              <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1">
                <h3 className="min-w-0 text-base font-bold text-strong">{note.title}</h3>
                <span className="shrink-0 text-xs font-medium text-faint">
                  {formatNoteTimestamp(note.updatedAt)}
                </span>
              </div>
              <div className="markdown-body mt-3 text-sm text-body">
                <WorkspaceMarkdownMessage
                  content={note.content}
                  onSeek={(request) => onSeek(video.id, request)}
                  noteImageContext={{ seriesId, videoId: video.id, durationSeconds: Number.POSITIVE_INFINITY }}
                />
              </div>
            </article>
          ))}
        </section>
      ))}
    </div>
  );
}
