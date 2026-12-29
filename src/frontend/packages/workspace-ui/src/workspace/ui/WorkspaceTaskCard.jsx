import { ChevronRight, CircleAlert, CircleCheck, CircleSlash, LoaderCircle, X } from "lucide-react";
import { createPortal } from "react-dom";

const STATES = {
  running: { Icon: LoaderCircle, tone: "text-accent", iconClass: "animate-spin motion-reduce:animate-none" },
  completed: { Icon: CircleCheck, tone: "text-success" },
  failed: { Icon: CircleAlert, tone: "text-danger" },
  cancelled: { Icon: CircleSlash, tone: "text-faint" },
};

/**
 * One generation task in two lines. The page gives it a dock (sidebar foot, or a strip under the
 * panels when the sidebar is closed), so it never covers the player controls or the action buttons.
 */
export function WorkspaceTaskCard({ dock, state = "running", title, detail, hint, progress = null, onOpen, openLabel, onDismiss }) {
  const { Icon, tone, iconClass = "" } = STATES[state] ?? STATES.completed;
  const running = state === "running";
  const card = (
    <div className="flex w-full max-w-md items-center rounded-2xl border border-line bg-raised shadow-sm">
      <button type="button" onClick={onOpen} aria-label={openLabel} title={hint}
        className="group flex min-w-0 flex-1 items-center gap-3 rounded-2xl px-3.5 py-2.5 text-left transition-colors hover:bg-soft/60">
        <Icon size={18} aria-hidden="true" className={`shrink-0 ${tone} ${iconClass}`} />
        <span className="min-w-0 flex-1">
          <span className="flex items-baseline justify-between gap-2 text-xs font-semibold">
            <span className={`truncate ${state === "failed" ? "text-danger" : "text-strong"}`}>{title}</span>
            {running && <span className="shrink-0 tabular-nums text-accent">{progress == null ? "进行中" : `${Math.round(progress)}%`}</span>}
          </span>
          {detail && <span className="mt-0.5 block truncate text-xs text-subtle">{detail}</span>}
          {running && <progress className="workspace-progress mt-1.5 block h-1 w-full" aria-label="生成进度" max={100} value={progress ?? undefined} />}
        </span>
        <ChevronRight size={14} aria-hidden="true" className="shrink-0 text-faint group-hover:text-accent" />
      </button>
      {onDismiss && (
        <button type="button" onClick={onDismiss} aria-label="关闭任务提示"
          className="mr-2 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-lg text-faint transition-colors hover:bg-soft hover:text-strong">
          <X size={14} />
        </button>
      )}
    </div>
  );
  // The extension's standalone video panel has no workspace sidebar or footer.
  return dock ? createPortal(card, dock) : (
    <div className="absolute inset-x-3 bottom-3 z-40 flex justify-center">{card}</div>
  );
}
