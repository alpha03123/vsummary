import { useEffect, useState } from "react";
import { ArrowRight, CircleArrowUp, X } from "lucide-react";
import { useWorkspaceRuntime } from "@alpha03123/vsummary-workspace-ui";
import { useApplicationUpdate } from "../model/applicationUpdate";

function UpdateNotice({ data, onOpen }) {
  const { host: { storage } } = useWorkspaceRuntime();
  const key = `update-notice:${data.latestVersion}`;
  const [visible, setVisible] = useState(() => !storage.getItem(key));
  useEffect(() => {
    if (!visible) return;
    storage.setItem(key, "seen");
    const dismiss = () => setVisible(false);
    const onKey = (event) => { if (event.key === "Escape") dismiss(); };
    window.addEventListener("keydown", onKey);
    window.addEventListener("scroll", dismiss, true);
    return () => {
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", dismiss, true);
    };
  }, [key, storage, visible]);

  if (!visible) return null;
  return (
    <aside aria-label="版本更新提示" className="absolute -right-20 top-full mt-3.5 w-64 max-w-[calc(100vw-5rem)] rounded-2xl border border-line bg-raised px-4 py-3 text-left shadow-lg sm:-right-5">
      <span aria-hidden="true" className="absolute -top-1.5 right-[5.5rem] h-2.5 w-2.5 rotate-45 border-l border-t border-line bg-raised sm:right-12" />
      <div className="flex items-center justify-between gap-2">
        <strong className="text-sm text-strong">{data.latestVersion} 可以更新</strong>
        <button type="button" aria-label="关闭更新提示" className="-mr-1 rounded-md p-1 text-subtle hover:bg-soft" onClick={() => setVisible(false)}><X size={15} /></button>
      </div>
      <p className="mb-2 mt-1 text-xs leading-5 text-subtle">
        {data.requiresFullPackage ? "本次升级需要下载完整安装包。" : "可在应用内自动更新，保留数据和设置。"}
      </p>
      <button type="button" onClick={onOpen} className="inline-flex items-center gap-1 text-xs font-semibold text-accent hover:underline">
        查看更新 <ArrowRight size={13} />
      </button>
    </aside>
  );
}

export function LocalVersionBadge({ settingsOpen, onOpenUpdate }) {
  const { snapshot: { status, data } } = useApplicationUpdate();

  if (status === "available") {
    const label = `可更新至 ${data.latestVersion}，当前 ${data.currentVersion}，打开应用更新`;
    return (
      <div className="relative flex">
        <button
          type="button"
          onClick={onOpenUpdate}
          title={label}
          aria-label={label}
          className="inline-flex items-center gap-1.5 rounded-full border border-accent/30 bg-accent/10 px-2 py-0.5 text-[11px] font-semibold text-accent transition-colors hover:bg-accent/15 focus-visible:ring-2 focus-visible:ring-accent/40 dark:bg-accent dark:text-on-accent dark:hover:bg-accent/90 sm:px-2.5"
        >
          <CircleArrowUp size={13} strokeWidth={2.5} aria-hidden="true" />
          <span className="hidden sm:inline">可更新</span>
          <span className="inline-flex h-[1.5em] items-center sm:hidden"><span className="h-1.5 w-1.5 rounded-full bg-current" /></span>
        </button>
        {!settingsOpen && <UpdateNotice key={data.latestVersion} data={data} onOpen={onOpenUpdate} />}
      </div>
    );
  }

  if (!data?.currentVersion) return null;
  const label = status === "source" ? "源码版，查看本地更新日志" : "查看应用更新";
  return (
    <button type="button" title={label} onClick={onOpenUpdate} className="rounded-full border border-line/80 bg-muted px-2.5 py-0.5 text-[11px] font-semibold text-subtle hover:bg-soft hover:text-strong">
      {data.currentVersion}
    </button>
  );
}
