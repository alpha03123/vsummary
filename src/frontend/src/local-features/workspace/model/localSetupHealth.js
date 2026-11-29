/**
 * Evaluates local workspace required setup items and runtime health advisories.
 * Shared across the Home onboarding banner, top toolbar health pill, and Settings "setup" tab.
 */

export function evaluateLocalSetupHealth({
  ui = {},
  fasterWhisperModels = [],
  ragModels = [],
  fasterWhisperModelsLoading = false,
  ragModelsLoading = false,
} = {}) {
  const isOllama = ui.llmProvider === "ollama";
  const hasLlmKey = Boolean(ui.hasOpenaiApiKey || ui.openaiApiKeyMasked || ui.openaiApiKey?.trim());
  const hasLlmModel = Boolean(ui.openaiModel?.trim());
  const hasLlmBaseUrl = Boolean(ui.openaiBaseUrl?.trim());

  const llmMissingParts = [];
  if (!isOllama && !hasLlmKey) llmMissingParts.push("API Key");
  if (isOllama && !hasLlmBaseUrl) llmMissingParts.push("Ollama 地址");
  if (!hasLlmModel) llmMissingParts.push("模型名称");

  const llmReady = llmMissingParts.length === 0;
  const llmItem = {
    id: "llm",
    required: true,
    tab: "keys",
    title: "大模型接口",
    status: llmReady ? "ready" : "missing",
    summary: llmReady
      ? `已配置 ${ui.openaiModel.trim()}`
      : `缺少：${llmMissingParts.join("、")}`,
    description: isOllama
      ? "用于生成 AI 概括、思维导图、知识卡片与问答（本地 Ollama 无需 API Key）。"
      : "填写 OpenAI 兼容接口地址、模型名称与 API Key 后即可生成 AI 总结与问答。",
    missingParts: llmMissingParts,
  };

  const asrProvider = ["faster_whisper", "whisper_cpp", "aliyun_bailian"].includes(ui.asrProvider)
    ? ui.asrProvider
    : "faster_whisper";

  let asrItem;
  if (asrProvider === "aliyun_bailian") {
    const hasAsrKey = Boolean(ui.hasAsrApiKey || ui.asrApiKeyMasked || ui.asrApiKey?.trim());
    const hasAsrModel = Boolean((ui.asrCloudModel || "paraformer-v2").trim());
    const asrReady = hasAsrKey && hasAsrModel;
    asrItem = {
      id: "asr",
      required: true,
      tab: "ai",
      title: "语音转写（阿里云百炼）",
      status: asrReady ? "ready" : "missing",
      summary: asrReady
        ? `已配置 ${ui.asrCloudModel || "paraformer-v2"}`
        : "尚未配置阿里云百炼 ASR API Key（或可改用本地 Faster-Whisper）",
      description: "推荐使用阿里云百炼（云端免下模型，开箱即用）或本地 Faster-Whisper 进行视频语音转写。",
      provider: asrProvider,
      recommendedModelId: null,
    };
  } else {
    const models = Array.isArray(fasterWhisperModels) ? fasterWhisperModels : [];
    const selectedModel = models.find((m) => m.id === ui.asrModelQuality) ?? null;
    const downloadedModel = models.find((m) => m.downloaded) ?? null;
    const runningModel = models.find((m) => m.status === "running") ?? null;
    const recommendedModel = selectedModel ?? models.find((m) => m.recommended) ?? models[0] ?? null;

    let status = "missing";
    let summary = asrProvider === "whisper_cpp"
      ? "推荐改用 Faster-Whisper 或阿里云百炼"
      : "尚未下载 Faster-Whisper 模型（或可改用阿里云百炼）";
    if (runningModel) {
      status = "downloading";
      summary = `正在下载 ${runningModel.label || runningModel.id}...`;
    } else if (selectedModel?.downloaded) {
      status = "ready";
      summary = `已就绪：${selectedModel.label || selectedModel.id}`;
    } else if (downloadedModel) {
      status = "ready";
      summary = `已下载：${downloadedModel.label || downloadedModel.id}`;
    } else if (fasterWhisperModelsLoading && models.length === 0) {
      status = "checking";
      summary = "正在检查本地语音模型...";
    } else if (asrProvider === "faster_whisper" && recommendedModel) {
      summary = `推荐下载 Faster-Whisper ${recommendedModel.label || recommendedModel.id}，或改用阿里云百炼`;
    }

    asrItem = {
      id: "asr",
      required: true,
      tab: "ai",
      title: `语音转写（${asrProvider === "whisper_cpp" ? "whisper.cpp" : "Faster-Whisper"}）`,
      status,
      summary,
      description: "推荐使用本地 Faster-Whisper（有 NVIDIA 显卡，需下载 1 个语音模型）或阿里云百炼云端转写。",
      provider: asrProvider,
      recommendedModelId: asrProvider === "faster_whisper" ? (recommendedModel?.id ?? null) : null,
      recommendedModelLabel: asrProvider === "faster_whisper" ? (recommendedModel?.label || recommendedModel?.id || null) : null,
    };
  }

  const ragList = Array.isArray(ragModels) ? ragModels : [];
  const embeddingModel = ragList.find((m) => m.key === "embedding") ?? null;
  let ragStatus = "missing";
  let ragSummary = "尚未下载向量模型 bge-small-zh-v1.5";
  if (embeddingModel?.status === "running") {
    ragStatus = "downloading";
    ragSummary = "正在下载向量模型 bge-small-zh-v1.5...";
  } else if (embeddingModel?.downloaded) {
    ragStatus = "ready";
    ragSummary = `已就绪：${embeddingModel.label || "bge-small-zh-v1.5"}`;
  } else if (ragModelsLoading && ragList.length === 0) {
    ragStatus = "checking";
    ragSummary = "正在检查向量模型状态...";
  }

  const ragItem = {
    id: "rag",
    required: true,
    tab: "network",
    title: "知识检索向量模型（RAG）",
    status: ragStatus,
    summary: ragSummary,
    description: "用于自动建立视频知识库索引、跨视频检索与 AI 问答引用；缺失会导致索引任务无法运行。",
    modelKey: "embedding",
  };

  const requiredItems = [llmItem, asrItem, ragItem];

  const isHighReasoning = ui.reasoningEffort === "high";
  const reasoningLabelMap = { none: "无", low: "低", medium: "中", high: "高" };
  const reasoningLabel = reasoningLabelMap[ui.reasoningEffort] ?? "无";
  const advisories = [
    {
      id: "reasoning_effort",
      required: false,
      tab: "keys",
      title: "模型思考强度",
      status: isHighReasoning ? "warning" : "ready",
      summary: isHighReasoning
        ? "当前为「高」，会显著拖慢 AI 概括和思维导图生成速度"
        : `当前为「${reasoningLabel}」（响应速度正常）`,
      description: isHighReasoning
        ? "高思考深度会消耗大量推理 token，容易拉长等待时间或触发输出上限截断；日常总结建议设为「低」或「无」。"
        : "保持「无」或「低」可在质量与生成速度之间获得最佳平衡。",
    },
  ];

  const missingRequired = requiredItems.filter((item) => item.status === "missing");
  const downloadingItems = requiredItems.filter((item) => item.status === "downloading");
  const checkingItems = requiredItems.filter((item) => item.status === "checking");
  const warningAdvisories = advisories.filter((item) => item.status === "warning");

  const readyRequiredCount = requiredItems.filter((item) => item.status === "ready").length;
  const allRequiredReady = missingRequired.length === 0 && downloadingItems.length === 0 && checkingItems.length === 0;

  let overallStatus = "ready";
  if (missingRequired.length > 0) {
    overallStatus = "missing";
  } else if (downloadingItems.length > 0) {
    overallStatus = "downloading";
  } else if (checkingItems.length > 0) {
    overallStatus = "checking";
  } else if (warningAdvisories.length > 0) {
    overallStatus = "warning";
  }

  return {
    requiredItems,
    advisories,
    missingRequired,
    missingRequiredCount: missingRequired.length,
    downloadingCount: downloadingItems.length,
    warningCount: warningAdvisories.length,
    readyRequiredCount,
    totalRequiredCount: requiredItems.length,
    allRequiredReady,
    overallStatus,
  };
}
