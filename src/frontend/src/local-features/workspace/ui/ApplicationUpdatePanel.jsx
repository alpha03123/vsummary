import { useEffect, useState } from "react";
import { ArrowRight, CheckCircle2, ChevronDown, Download, ExternalLink, LoaderCircle, RefreshCw } from "lucide-react";
import ReactMarkdown from "react-markdown";
import { useWorkspaceRuntime } from "@alpha03123/vsummary-workspace-ui";

function webLink(url) {
  if (!url || !URL.canParse(url)) return undefined;
  return ["https:", "http:"].includes(new URL(url).protocol) ? url : undefined;
}

function NoteHeading({ children }) {
  return <h5 className="mb-1 mt-3 font-semibold text-strong first:mt-0">{children}</h5>;
}

const markdownComponents = {
  h1: NoteHeading, h2: NoteHeading, h3: NoteHeading, h4: NoteHeading, h5: NoteHeading, h6: NoteHeading,
  a: ({ href, children }) => href
    ? <a className="text-accent underline" href={href} target="_blank" rel="noreferrer">{children}</a>
    : <span>{children}</span>,
  ul: ({ children }) => <ul className="list-disc space-y-1 pl-5 marker:text-subtle">{children}</ul>,
  ol: ({ children }) => <ol className="list-decimal space-y-1 pl-5">{children}</ol>,
  pre: ({ children }) => <pre className="overflow-x-auto rounded-lg bg-muted p-3">{children}</pre>,
};

function ReleaseNotes({ notes, releasesUrl, currentVersion, source }) {
  return (
    <section aria-label="更新内容">
      <div className="flex items-center justify-between">
        <h4 className="text-base font-bold text-strong">更新内容</h4>
        {webLink(releasesUrl) && (
          <a href={releasesUrl} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 text-xs font-medium text-accent hover:underline">
            查看发布页 <ExternalLink size={13} />
          </a>
        )}
      </div>
      {notes.length === 0 && <p className="mt-3 text-sm text-subtle">此版本暂未提供应用内更新日志。</p>}
      {notes.map(({ version, body }, index) => {
        const text = body.trim();
        const [first, ...rest] = text.split(/\r?\n/);
        const markdown = first.replace(/^#{1,6}\s+/, "").trim() === version ? rest.join("\n") : text;
        return (
          <details key={version} open={source ? version === currentVersion : index === 0} className="group border-b border-line last:border-0">
            <summary className="flex cursor-pointer list-none items-center gap-2 py-3 text-sm font-semibold text-body hover:text-accent">
              <ChevronDown size={15} className="-rotate-90 transition-transform group-open:rotate-0" />
              {version}
              {(source ? version === currentVersion : index === 0) && (
                <span className="rounded-md bg-accent/10 px-1.5 py-0.5 text-[11px] text-accent">{source ? "当前" : "最新"}</span>
              )}
            </summary>
            <div className="break-words pb-4 pl-6 text-[13px] leading-relaxed text-body">
              <ReactMarkdown skipHtml disallowedElements={["img"]} urlTransform={webLink} components={markdownComponents}>
                {markdown}
              </ReactMarkdown>
            </div>
          </details>
        );
      })}
    </section>
  );
}

const primary = "inline-flex shrink-0 items-center justify-center gap-2 rounded-xl bg-accent px-4 py-2.5 text-sm font-semibold text-on-accent shadow-sm transition-colors hover:bg-accent/90 disabled:opacity-70";

function RestartCountdown({ restartAt }) {
  const [now, setNow] = useState(Date.now);
  const remaining = Math.ceil((restartAt - now) / 1000);
  useEffect(() => {
    if (remaining <= 0) return;
    const timer = window.setTimeout(() => setNow(Date.now()), 1000);
    return () => window.clearTimeout(timer);
  }, [remaining]);
  return remaining > 0 ? `${remaining} 秒后重启` : "正在重启";
}

export function ApplicationUpdatePanel({ update, onCheck, onConfirm }) {
  const { status, data, detail } = update;
  const { host: { storage } } = useWorkspaceRuntime();
  const available = status === "available";
  const full = available && data.requiresFullPackage;
  const current = status === "current";
  const failed = status === "failed";
  const busy = ["idle", "checking", "applying", "completed"].includes(status);
  const downloadUrl = webLink(data?.fullPackageUrl) ?? webLink(data?.releasesUrl);
  const latest = data?.latestVersion;
  useEffect(() => {
    if (available) storage.setItem(`update-notice:${latest}`, "seen");
  }, [available, latest, storage]);

  function action() {
    if (status === "source") return null;
    if (busy) {
      const label = status === "completed" ? <RestartCountdown restartAt={update.restartAt} />
        : status === "applying" ? "正在准备" : "检查中";
      return <button type="button" disabled className={primary}><LoaderCircle size={16} className="animate-spin" />{label}</button>;
    }
    if (full && downloadUrl) {
      return <a className={primary} href={downloadUrl} target="_blank" rel="noreferrer"><Download size={16} />下载完整包</a>;
    }
    if (available && data.canApply) {
      return <button type="button" className={primary} onClick={onConfirm}><Download size={16} />立即更新</button>;
    }
    return <button type="button" className={primary} onClick={onCheck}><RefreshCw size={15} />{failed ? "重新检查" : "检查更新"}</button>;
  }

  return (
    <>
      <section aria-label="应用更新" className="space-y-5">
        <div className="flex items-center justify-between">
          <h3 className="text-2xl font-bold text-strong">应用更新</h3>
          {available && (
            <button type="button" className="inline-flex items-center gap-1.5 text-xs font-medium text-subtle hover:text-accent" onClick={onCheck}>
              <RefreshCw size={13} />检查更新
            </button>
          )}
        </div>
        <div className="rounded-2xl border border-line bg-gradient-to-br from-accent/[0.07] to-muted px-6 py-5">
          <div className="flex flex-wrap items-center justify-between gap-4">
            <div className="flex flex-wrap items-center gap-5">
              <div>
                <div className="flex items-center gap-2 text-xs font-medium text-subtle">
                  当前版本
                  {data?.variant && <span className="rounded-md border border-line-strong px-1.5 text-[11px] font-semibold uppercase">{data.variant}</span>}
                </div>
                <p className="mt-1 text-2xl font-bold text-strong">
                  {data?.currentVersion ?? "—"}
                  {status === "source" && data.currentVersion !== "源码版" && <span className="text-base font-medium text-subtle"> · 源码版</span>}
                </p>
              </div>
              {latest && latest !== data.currentVersion && !current && (
                <>
                  <ArrowRight className="mt-4 text-faint" size={19} />
                  <div>
                    <p className="text-xs font-medium text-subtle">{full ? "最新版本 · 需完整包" : "最新版本"}</p>
                    <p className="mt-1 text-2xl font-bold text-accent">{latest}</p>
                  </div>
                </>
              )}
            </div>
            {action()}
          </div>
          <p aria-live="polite" className={`mt-4 flex items-center gap-1.5 text-[13px] leading-5 ${failed ? "text-danger" : current ? "text-success" : "text-subtle"}`}>
            {current && <CheckCircle2 size={15} />}
            {detail}
          </p>
        </div>
      </section>
      {data?.releaseNotes && !failed && (
        <ReleaseNotes notes={data.releaseNotes} releasesUrl={data.releasesUrl} currentVersion={data.currentVersion} source={status === "source"} />
      )}
    </>
  );
}
