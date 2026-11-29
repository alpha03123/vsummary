import { AlertTriangle, CheckCircle2, LoaderCircle, Sparkles } from "lucide-react";
import { evaluateLocalSetupHealth } from "../model/localSetupHealth";

/**
 * First-run setup checklist banner on the home screen.
 * Surfaces every missing required setting (LLM, ASR, RAG embedding) with one-click jump to Settings -> setup.
 */
export function LocalSetupBanner({ state, onOpenSetup }) {
  const health = evaluateLocalSetupHealth({
    ui: state.ui,
    fasterWhisperModels: state.fasterWhisperModels,
    ragModels: state.ragModels,
    fasterWhisperModelsLoading: state.fasterWhisperModelsLoading,
    ragModelsLoading: state.ragModelsLoading,
  });

  if (health.overallStatus === "checking" || (health.missingRequiredCount === 0 && health.downloadingCount === 0)) {
    return null;
  }

  return (
    <section
      aria-label="新手指引与必填配置检查"
      className="mb-8 rounded-2xl border border-warning-border/80 bg-warning-subtle/70 p-4 text-left shadow-sm"
    >
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div className="flex items-start gap-3">
          <div className="mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-xl bg-warning/15 text-warning">
            <Sparkles size={16} aria-hidden="true" />
          </div>
          <div className="min-w-0">
            <p className="text-sm font-bold text-strong">
              {health.missingRequiredCount > 0
                ? `新手指引：还差 ${health.missingRequiredCount} 项必配项即可流畅使用`
                : "正在准备必需模型，完成后即可流畅使用"}
            </p>
            <p className="mt-0.5 text-xs text-subtle">
              已把所有必填项（模型接口、语音转写、知识库向量模型）汇总在「控制中心 → 快速配置」中，可一站完成。
            </p>
          </div>
        </div>
        <button
          type="button"
          onClick={() => onOpenSetup("setup")}
          className="shrink-0 rounded-xl bg-accent px-3.5 py-2 text-xs font-semibold text-on-accent transition-opacity hover:opacity-90"
        >
          前往快速配置
        </button>
      </div>

      <div className="mt-3.5 grid grid-cols-1 gap-2 sm:grid-cols-3">
        {health.requiredItems.map((item) => {
          const isReady = item.status === "ready";
          const isDownloading = item.status === "downloading";
          return (
            <button
              key={item.id}
              type="button"
              onClick={() => onOpenSetup("setup")}
              className={`flex items-center gap-2.5 rounded-xl border px-3 py-2 text-left transition-colors ${
                isReady
                  ? "border-line/70 bg-surface/80 text-subtle"
                  : isDownloading
                    ? "border-accent/35 bg-surface text-strong hover:border-accent/60"
                    : "border-warning-border/80 bg-surface text-strong hover:border-accent/50"
              }`}
            >
              {isReady ? (
                <CheckCircle2 size={15} className="shrink-0 text-success" aria-hidden="true" />
              ) : isDownloading ? (
                <LoaderCircle size={15} className="shrink-0 animate-spin text-accent" aria-hidden="true" />
              ) : (
                <AlertTriangle size={15} className="shrink-0 text-warning" aria-hidden="true" />
              )}
              <div className="min-w-0 flex-1">
                <p className="truncate text-xs font-semibold text-strong">{item.title}</p>
                <p className="truncate text-[11px] text-subtle">{item.summary}</p>
              </div>
            </button>
          );
        })}
      </div>
    </section>
  );
}
