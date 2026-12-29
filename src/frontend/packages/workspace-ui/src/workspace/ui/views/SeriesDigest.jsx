import { useEffect, useState } from "react";
import { Download, LoaderCircle, RefreshCw, Sparkles } from "lucide-react";
import { useWorkspaceRuntime } from "../../../runtime/WorkspaceProvider";
import { formatTotalMinutes } from "./WorkspaceStudyPlanView";
import { WorkspaceMarkdownMessage } from "../shared/WorkspaceMarkdownMessage";

export function SeriesDigest({ series, onPreviews, onOpenVideo }) {
  const { api, host } = useWorkspaceRuntime();
  const [digest, setDigest] = useState(null);
  const [revision, setRevision] = useState(0);
  const [jobId, setJobId] = useState(null);
  const [progress, setProgress] = useState(null);
  const [pending, setPending] = useState(false);
  const [error, setError] = useState("");
  const count = series.videos.filter((video) => video.processed).length;
  const inputs = JSON.stringify(series.videos.map(({ id, processed, summaryVersion }) => [id, processed, summaryVersion]));

  useEffect(() => {
    const controller = new AbortController();
    api.loadSeriesDigest(series.id, controller.signal).then((data) => {
      if (controller.signal.aborted) return;
      setDigest(data);
      onPreviews(data.previews);
      setError(data.error || "");
      setJobId(data.job_id);
    }).catch((reason) => {
      if (!controller.signal.aborted) setError(reason.message);
    });
    return () => controller.abort();
  }, [api, series.id, inputs, revision]);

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
  const videoLinks = new Map(series.videos.filter(v => v.processed).map(v => [v.id, () => onOpenVideo?.(v.id)]));
  const duration = series.videos.reduce((sum,v) => sum + (v.durationSeconds ?? 0), 0);
  const busy = jobId || pending;
  const base = `/api/series/${encodeURIComponent(series.id)}/digest/export`;
  return (
    <article className="w-full max-w-3xl">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h2 className="break-words text-xl font-bold tracking-tight text-strong">{series.title}</h2>
          <p className="mt-1 text-xs text-subtle">共 {series.videos.length} 集{count < series.videos.length && ` · ${count} 集已有概括`}{duration > 0 && ` · 总时长 ${formatTotalMinutes(Math.ceil(duration / 60))}`}</p>
        </div>
        <div className="flex flex-wrap items-center gap-3 text-xs font-medium text-subtle">
          {content && ["md", "html"].map((format) => (
            <a key={format} href={api.resourceUrl(`${base}?format=${format}`)} download
              className="inline-flex items-center gap-1 hover:text-accent">
              <Download size={13} />{format === "md" ? "Markdown" : "HTML"}
            </a>
          ))}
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
          : digest.stale ? "系列内容有更新，重新生成后全局概括才会同步。"
          : !content ? count < series.videos.length
            ? `将根据已有概括的 ${count} 集提炼重点，其余 ${series.videos.length - count} 集暂不纳入。`
            : `将根据全部 ${count} 集的 AI 概括，提炼整个系列的重点。` : null}
        {error && <div className="mt-2 text-warning" role="alert">
          {error}{content && " 上次生成的概括已保留。"}
          {!digest && <button type="button" className="ml-2 underline" onClick={() => setRevision((n) => n + 1)}>重新读取</button>}
        </div>}
      </div>
      {content && <div className="markdown-body mt-3 text-base text-body [&>div]:gap-0 [&_p]:leading-8 [&_ol]:list-decimal [&_ul]:list-disc">
        <WorkspaceMarkdownMessage content={content} videoLinks={videoLinks} />
      </div>}
    </article>
  );
}
