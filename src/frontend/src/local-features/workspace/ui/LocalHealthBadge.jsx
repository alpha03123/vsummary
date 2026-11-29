import { AlertTriangle, CheckCircle2, LoaderCircle } from "lucide-react";
import { evaluateLocalSetupHealth } from "../model/localSetupHealth";

/**
 * Compact toolbar pill surfacing local environment readiness (LLM, ASR, RAG, and speed advisories).
 */
export function LocalHealthBadge({ state, onOpenSetup }) {
  const health = evaluateLocalSetupHealth({
    ui: state.ui,
    fasterWhisperModels: state.fasterWhisperModels,
    ragModels: state.ragModels,
    fasterWhisperModelsLoading: state.fasterWhisperModelsLoading,
    ragModelsLoading: state.ragModelsLoading,
  });

  if (health.overallStatus === "checking") {
    return null;
  }

  if (health.missingRequiredCount > 0) {
    const missingNames = health.missingRequired.map((item) => item.title).join("、");
    return (
      <button
        type="button"
        onClick={onOpenSetup}
        title={`尚有 ${health.missingRequiredCount} 项必配项未完成：${missingNames}`}
        aria-label={`待配置 ${health.missingRequiredCount} 项必配项，点击打开快速配置`}
        className="inline-flex items-center gap-1.5 rounded-full border border-warning-border bg-warning-subtle px-2.5 py-0.5 text-[11px] font-semibold text-warning transition-colors hover:bg-warning-subtle/80 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-warning/40"
      >
        <AlertTriangle size={12} aria-hidden="true" />
        <span>待配置 ({health.missingRequiredCount})</span>
      </button>
    );
  }

  if (health.downloadingCount > 0) {
    return (
      <button
        type="button"
        onClick={onOpenSetup}
        title="正在下载必需模型，点击查看进度"
        className="inline-flex items-center gap-1.5 rounded-full border border-accent/30 bg-accent/10 px-2.5 py-0.5 text-[11px] font-semibold text-accent transition-colors hover:bg-accent/15 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/40"
      >
        <LoaderCircle size={12} className="animate-spin" aria-hidden="true" />
        <span>模型下载中</span>
      </button>
    );
  }

  if (health.warningCount > 0) {
    return (
      <button
        type="button"
        onClick={onOpenSetup}
        title={health.advisories.find((a) => a.status === "warning")?.summary || "查看环境健康提示"}
        className="inline-flex items-center gap-1.5 rounded-full border border-warning-border/70 bg-warning-subtle/60 px-2.5 py-0.5 text-[11px] font-semibold text-warning transition-colors hover:bg-warning-subtle focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-warning/40"
      >
        <AlertTriangle size={12} aria-hidden="true" />
        <span>性能提示</span>
      </button>
    );
  }

  return (
    <button
      type="button"
      onClick={onOpenSetup}
      title="所有必配项已就绪，点击查看环境健康状态"
      className="inline-flex items-center gap-1.5 rounded-full border border-line/80 bg-muted px-2.5 py-0.5 text-[11px] font-semibold text-subtle transition-colors hover:border-accent/40 hover:text-strong focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/30"
    >
      <CheckCircle2 size={12} className="text-success" aria-hidden="true" />
      <span>环境就绪</span>
    </button>
  );
}
