import { useEffect, useRef, useState } from "react";
import { LoaderCircle, RefreshCw, Sparkles } from "lucide-react";
import { useWorkspaceRuntime } from "../../../runtime/WorkspaceProvider";
import { formatTotalMinutes } from "./WorkspaceStudyPlanView";
import { DigestReading } from "./DigestReading";

export function SeriesDigest({ series, onOpenVideo, onPlay, onAvailability }) {
  const { api, host } = useWorkspaceRuntime();
  const [digest, setDigest] = useState(null);
  const [revision, setRevision] = useState(0);
  const [jobId, setJobId] = useState(null);
  const [progress, setProgress] = useState(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const [playError, setPlayError] = useState("");
  const playbackCheck = useRef(null);
  useEffect(() => () => playbackCheck.current?.abort(), []);

  async function openSegment(videoId, request) {
    if (!host.canPlayVideo) return onPlay(videoId, request);
    playbackCheck.current?.abort();
    const controller = new AbortController();
    playbackCheck.current = controller;
    setPlayError("");
    try {
      const allowed = await host.canPlayVideo(series.id, videoId, controller.signal);
      if (controller.signal.aborted) return;
      if (allowed) onPlay(videoId, request);
      else onOpenVideo(videoId, request);
    } catch (reason) {
      if (!controller.signal.aborted) setPlayError(reason.message);
    }
  }
  const count = series.videos.filter((video) => video.processed).length;
  const inputs = JSON.stringify(series.videos.map(({ id, processed, summaryVersion }) => [id, processed, summaryVersion]));

  useEffect(() => {
    const controller = new AbortController();
    api.loadSeriesDigest(series.id, controller.signal).then((data) => {
      if (controller.signal.aborted) return;
      setDigest(data);
      onAvailability?.(data.content ? series.id : null);
      setError(data.error || "");
      setJobId(data.job_id);
    }).catch((reason) => {
      if (!controller.signal.aborted) setError(reason.message);
    });
    return () => controller.abort();
  }, [api, series.id, inputs, revision, onAvailability]);

  useEffect(() => {
    if (!jobId) return;
    return api.subscribeDurableJobProgress(jobId, (event) => {
      if (["completed", "failed", "cancelled"].includes(event.status)) {
        setJobId(null);
        setProgress(null);
        if (event.status === "completed") setRevision((value) => value + 1);
        if (event.status === "failed") setError(event.error || "全局概括生成失败");
      } else {
        setProgress(event);
      }
    });
  }, [api, jobId]);

  async function submit() {
    setPending(true);
    setError("");
    try {
      if (jobId) {
        await api.cancelDurableJob(jobId);
      } else {
        if (host.confirmGeneration && !await host.confirmGeneration({
          resource_type: "series", resource_id: series.id, operation: "generate_series_digest",
        })) return;
        const job = await api.generateSeriesDigest(series.id);
        setJobId(job.job_id);
      }
    } catch (reason) {
      setError(reason.message);
    } finally {
      setPending(false);
    }
  }

  const content = digest?.content;
  const duration = series.videos.reduce((sum,v) => sum + (v.durationSeconds ?? 0), 0);
  const busy = jobId || pending;
  const changes = digest?.changes;
  const changed = changes && [changes.added && `新增 ${changes.added} 集`, changes.updated && `${changes.updated} 集概括有更新`, changes.removed && `移除 ${changes.removed} 集`].filter(Boolean).join("，");
  return (
    <article className="w-full max-w-3xl">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h2 className="break-words text-xl font-bold tracking-tight text-strong">{series.title}</h2>
          <p className="mt-1 text-xs text-subtle">共 {series.videos.length} 集{count < series.videos.length && ` · ${count} 集已有概括`}{duration > 0 && ` · 总时长 ${formatTotalMinutes(Math.ceil(duration / 60))}`}</p>
        </div>
        <div className="flex flex-wrap items-center gap-3 text-xs font-medium text-subtle">
          {digest && (jobId || count > 0) && (!jobId || host.features.generationCancellation !== false) && (
            <button type="button" onClick={submit} disabled={pending || progress?.status === "cancelling"}
              className={`inline-flex items-center gap-1.5 rounded-full px-3.5 py-2 text-sm font-semibold disabled:opacity-50 ${
                content || busy ? "bg-soft text-body hover:text-accent" : "bg-accent text-on-accent hover:opacity-90"
              }`}>
              {busy ? <LoaderCircle size={15} className="animate-spin" /> : content ? <RefreshCw size={14} /> : <Sparkles size={15} />}
              {jobId ? "取消生成" : content ? "重新生成" : "生成全局概括"}
            </button>
          )}
        </div>
      </div>
      <div className="mt-3 text-sm leading-relaxed text-subtle" role="status">
        {jobId ? (
          <div className="space-y-2">
            <div className="flex justify-between gap-2">
              <span>{progress?.detail || "正在准备生成全局概括"}</span>
              {progress?.progress != null && <span>{Math.round(progress.progress)}%</span>}
            </div>
            <progress className="workspace-progress block h-1 w-full" aria-label="全局概括生成进度" max="100" value={progress?.progress ?? undefined} />
          </div>
        ) : !digest ? (error ? null : "正在读取全局概括…")
          : !count ? "至少有一集生成 AI 概括后，才能提炼整个系列的重点。"
          : digest.stale ? `${changed || "系列内容有更新"}，重新生成后主线会一起更新。`
          : !content ? count < series.videos.length
            ? `将根据已有概括的 ${count} 集提炼重点，其余 ${series.videos.length - count} 集暂不纳入。`
            : "生成后会补充整个系列的主线和跨集要点。" : null}
        {error && <div className="mt-2 text-warning" role="alert">
          {error}{content && " 上次生成的概括已保留。"}
          {!digest && <button type="button" className="ml-2 underline" onClick={() => setRevision((n) => n + 1)}>重新读取</button>}
        </div>}
      </div>
      {playError && <p role="alert" className="text-sm text-warning">{playError}</p>}
      {digest && <DigestReading series={series} digest={digest} onOpen={onOpenVideo} onPlay={openSegment} />}
    </article>
  );
}
