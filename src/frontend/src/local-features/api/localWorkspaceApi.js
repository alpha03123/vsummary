export function createLocalWorkspaceApi(coreApi, transport){const {fetchJson,toProgressSnapshot,loadProviderUsage}=coreApi;


async function loadApplicationUpdateStatus() {
  const payload = await fetchJson("/api/application-update", { cache: "no-store" });
  return {
    installationKind: payload.installation_kind,
    currentVersion: payload.current_version,
    variant: payload.variant,
    checkFailed: payload.check_failed,
    updateAvailable: Boolean(payload.update_available),
    canApply: Boolean(payload.can_apply),
    requiresFullPackage: Boolean(payload.requires_full_package),
    latestVersion: payload.latest_version,
    fullPackageUrl: payload.full_package_url,
    releasesUrl: payload.releases_url,
    releaseNotes: payload.release_notes ?? [],
    message: typeof payload.message === "string" ? payload.message : "",
  };
}

async function scheduleApplicationUpdate() {
  const payload = await fetchJson("/api/application-update/apply", { method: "POST" });
  return { targetVersion: payload.target_version, restartAfterSeconds: payload.restart_after_seconds };
}

const selectLegacyMigrationSource = () => fetchJson("/api/legacy-migration/select-source", { method: "POST" });

const inspectLegacyMigration = (path, convertHardlinks = false) => fetchJson("/api/legacy-migration/inspect", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ path, convert_hardlinks: convertHardlinks }),
});

const createLegacyMigrationRun = (path, includeData, convertHardlinks) => fetchJson("/api/legacy-migration/runs", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ path, include_data: includeData, convert_hardlinks: convertHardlinks, delete_verified_videos: true }),
});

const startLegacyMigrationRun = (runId) => fetchJson(`/api/legacy-migration/runs/${encodeURIComponent(runId)}/start`, { method: "POST" });
const loadLegacyMigrationRun = (runId) => fetchJson(`/api/legacy-migration/runs/${encodeURIComponent(runId)}`);
const loadLatestLegacyMigrationRun = () => fetchJson("/api/legacy-migration/latest");
const cancelLegacyMigrationRun = (runId) => fetchJson(`/api/legacy-migration/runs/${encodeURIComponent(runId)}/cancel`, { method: "POST" });

async function loadWorkspaceSettings() {
  return toWorkspaceSettings(await fetchJson("/api/settings"));
}

async function loadProviderSettings() {
  const payload = await fetchJson("/api/provider-settings");
  return toProviderSettings(payload);
}

async function loadOpenaiApiKey() {
  const payload = await fetchJson("/api/provider-settings/openai-api-key");
  return typeof payload.openai_api_key === "string" ? payload.openai_api_key : "";
}

async function loadAsrApiKey() {
  const payload = await fetchJson("/api/settings/asr-api-key");
  return typeof payload.asr_api_key === "string" ? payload.asr_api_key : "";
}

async function updateWorkspaceSettings(settings) {
  const payload = await fetchJson("/api/settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      theme: settings.theme,
      show_takeaways: settings.showTakeaways,
      transcript_enhancement_enabled: settings.transcriptEnhancementEnabled,
      asr_provider: settings.asrProvider,
      asr_model_quality: settings.asrModelQuality,
      transcription_mode: settings.transcriptionMode,
      asr_cloud_model: settings.asrCloudModel,
      asr_base_url: settings.asrBaseUrl,
      asr_api_key: settings.asrApiKey && settings.asrApiKey.trim() ? settings.asrApiKey : null,
      rag_embedding_device: settings.ragEmbeddingDevice,
      rag_max_hits: settings.ragMaxHits,
      rag_rerank_enabled: settings.ragRerankEnabled,
      web_search_enabled: settings.webSearchEnabled,
      window_tokens: settings.windowTokens,
      answer_detail_level: settings.answerDetailLevel,
      reasoning_effort: settings.reasoningEffort,
      talk_custom_prompt: settings.talkCustomPrompt,
      video_generation_concurrency: settings.videoGenerationConcurrency,
      chapter_visual_mode: settings.chapterVisualMode,
      max_visual_input_images: settings.maxVisualInputImages,
      note_visual_mode: settings.noteVisualMode,
      ai_summary_multimodal_enabled: settings.aiSummaryMultimodalEnabled,
      mindmap_visual_input: settings.mindmapVisualInput,
      cards_visual_input: settings.cardsVisualInput,
      note_max_images: settings.noteMaxImages,
      auto_generate_artifacts: settings.autoGenerateArtifacts,
      chaoxing_request_delay_seconds: settings.chaoxingRequestDelaySeconds,
      chaoxing_init_course_delay_seconds: settings.chaoxingInitCourseDelaySeconds,
      bilibili_quality: settings.bilibiliQuality,
      output_language: settings.outputLanguage,
    }),
  });
  return toWorkspaceSettings(payload);
}

async function updateProviderSettings(settings) {
  const payload = await fetchJson("/api/provider-settings", {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      llm_provider: settings.llmProvider,
      openai_base_url: settings.openaiBaseUrl,
      openai_model: settings.openaiModel,
      openai_api_key: settings.openaiApiKey.trim() ? settings.openaiApiKey : null,
      hf_endpoint: settings.hfEndpoint,
    }),
  });
  return toProviderSettings(payload);
}

function testProviderSettings(settings) {
  return withTimeout(45000, (signal) => fetchJson("/api/provider-settings/test", {
    method: "POST", signal, headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ llm_provider: settings.llmProvider, openai_base_url: settings.openaiBaseUrl, openai_model: settings.openaiModel, openai_api_key: settings.openaiApiKey.trim() ? settings.openaiApiKey : null, hf_endpoint: settings.hfEndpoint }),
  }));
}

function discoverProviderModels(settings) {
  return withTimeout(20000, async (signal) => {
    const payload = await fetchJson("/api/provider-settings/models", {
      method: "POST", signal, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ llm_provider: settings.llmProvider, openai_base_url: settings.openaiBaseUrl, openai_api_key: settings.openaiApiKey.trim() ? settings.openaiApiKey : null }),
    });
    if (!Array.isArray(payload.models)) throw new Error("模型探测响应无效");
    return payload.models.filter((model) => typeof model === "string" && model.trim());
  });
}

function testAsrSettings(settings) {
  return withTimeout(10000, (signal) => fetchJson("/api/settings/asr/test", {
    method: "POST", signal, headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ asr_provider: settings.asrProvider, asr_cloud_model: settings.asrCloudModel, asr_base_url: settings.asrBaseUrl, asr_api_key: settings.asrApiKey.trim() ? settings.asrApiKey : null }),
  }));
}

const loadFasterWhisperModels = (provider = "faster_whisper") => fetchJson(`/api/asr/${encodeURIComponent(provider)}/models`);
const loadRagModels = () => fetchJson("/api/rag/models");
const downloadRagModel = async (modelKey) => toDurableModelJob(await fetchJson(`/api/rag/models/${encodeURIComponent(modelKey)}/download`, { method: "POST" }));
const cancelRagModelDownload = (modelKey) => fetchJson(`/api/rag/models/${encodeURIComponent(modelKey)}/download/cancel`, { method: "POST" });
const downloadFasterWhisperModel = async (provider, modelId) => toDurableModelJob(await fetchJson(`/api/asr/${encodeURIComponent(provider)}/models/${encodeURIComponent(modelId)}/download`, { method: "POST" }));
const cancelFasterWhisperModelDownload = (provider, modelId) => fetchJson(`/api/asr/${encodeURIComponent(provider)}/models/${encodeURIComponent(modelId)}/download/cancel`, { method: "POST" });
const subscribeRagModelDownloadProgress = (modelKey, listener) => subscribeProgress(`/api/rag/models/${encodeURIComponent(modelKey)}/download/progress`, listener, "RAG 模型下载进度连接已中断");
const subscribeFasterWhisperModelDownloadProgress = (provider, modelId, listener) => subscribeProgress(`/api/asr/${encodeURIComponent(provider)}/models/${encodeURIComponent(modelId)}/download/progress`, listener, "模型下载进度连接已中断");

async function selectLocalMedia(folder) {
  const payload = await fetchJson(folder ? "/api/import/local/select?folder=true" : "/api/import/local/select", { method: "POST" });
  return { sourcePaths: Array.isArray(payload.source_paths) ? payload.source_paths.filter((path) => typeof path === "string" && path) : [], hardlinkAvailable: payload.hardlink_available !== false };
}

const relinkExternalVideo = (seriesId, videoId) => fetchJson(`/api/videos/${encodeURIComponent(seriesId)}/${encodeURIComponent(videoId)}/relink`, { method: "POST" });
const relinkSeriesFromFolder = (seriesId, videoId = null) => fetchJson(`/api/series/${encodeURIComponent(seriesId)}/relink-folder${videoId ? `?video_id=${encodeURIComponent(videoId)}` : ""}`, { method: "POST" });
async function importPaths(path, payload, onProgress) {
  const response = await transport.fetch(path + "?stream=true", {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(payload),
  });
  if (!response.ok) throw new Error((await response.json()).detail || "导入失败");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let pending = "";
  try {
    while (true) {
      const {value, done} = await reader.read();
      if (done) throw new Error("导入连接中断，请核对已导入的文件。");
      const lines = (pending + value).split("\n");
      pending = lines.pop();
      for (const line of lines) {
        const event = JSON.parse(line);
        if ("error" in event) throw new Error(event.error);
        if ("result" in event) return event.result;
        onProgress(event);
      }
    }
  } finally {
    reader.releaseLock();
  }
}

const importLocalSeries = (seriesTitle, sourcePaths, storageMode, progress) =>
  importPaths("/api/import/local/series/from-paths", {series_title: seriesTitle, source_paths: sourcePaths, storage_mode: storageMode}, progress);
const importLocalPlaygroundVideos = (sourcePaths, progress) =>
  importPaths("/api/import/local/playground/from-paths", {source_paths: sourcePaths}, progress);
const importLocalSeriesVideos = (seriesId, sourcePaths, progress) =>
  importPaths(`/api/import/local/series/${encodeURIComponent(seriesId)}/from-paths`, {source_paths: sourcePaths}, progress);

async function initExternalCookie(provider, options = {}) {
  const payload = await fetchJson(`/api/linked/${encodeURIComponent(provider)}/cookie/init`, { method: "POST", signal: options.signal });
  return { configured: payload.configured === true };
}

async function loadChaoxingStatus() { return { initialized: (await fetchJson("/api/linked/chaoxing/status")).initialized === true }; }
async function initChaoxing(options = {}) { return { initialized: (await fetchJson("/api/linked/chaoxing/init", { method: "POST", signal: options.signal })).initialized === true }; }
const cancelChaoxingInit = () => fetchJson("/api/linked/chaoxing/init/cancel", { method: "POST" });
async function loadChaoxingCourses() {
  const payload = await fetchJson("/api/linked/chaoxing/courses");
  return Array.isArray(payload) ? payload.map((course) => ({ courseKey: typeof course.course_key === "string" ? course.course_key : "", title: typeof course.title === "string" ? course.title : "", teacher: typeof course.teacher === "string" ? course.teacher : "", openTime: typeof course.open_time === "string" ? course.open_time : "" })).filter((course) => course.courseKey && course.title) : [];
}
async function importChaoxingCourse(courseKey) {
  const payload = await fetchJson("/api/linked/chaoxing/import/course", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ course_key: courseKey }) });
  const jobId = typeof payload.job_id === "string" ? payload.job_id : "";
  if (!jobId) throw new Error("超星导入任务未返回 job_id。");
  return { jobId, seriesId: typeof payload.series_id === "string" ? payload.series_id : "" };
}
const cancelChaoxingImport = (jobId) => fetchJson(`/api/linked/chaoxing/import/course/${encodeURIComponent(jobId)}/cancel`, { method: "POST" });

function toWorkspaceSettings(payload) {
  return { theme: payload.theme, showTakeaways: payload.show_takeaways, transcriptEnhancementEnabled: payload.transcript_enhancement_enabled, asrProvider: payload.asr_provider, asrModelQuality: payload.asr_model_quality, transcriptionMode: payload.transcription_mode, asrCloudModel: payload.asr_cloud_model, asrBaseUrl: payload.asr_base_url, hasAsrApiKey: payload.has_asr_api_key, asrApiKeyMasked: payload.asr_api_key_masked, asrApiKey: "", ragEmbeddingDevice: payload.rag_embedding_device, ragMaxHits: payload.rag_max_hits, ragRerankEnabled: payload.rag_rerank_enabled, webSearchEnabled: payload.web_search_enabled, windowTokens: payload.window_tokens, answerDetailLevel: payload.answer_detail_level, reasoningEffort: payload.reasoning_effort, talkCustomPrompt: payload.talk_custom_prompt, videoGenerationConcurrency: payload.video_generation_concurrency, chapterVisualMode: payload.chapter_visual_mode, maxVisualInputImages: payload.max_visual_input_images, noteVisualMode: payload.note_visual_mode, aiSummaryMultimodalEnabled: payload.ai_summary_multimodal_enabled === true, mindmapVisualInput: payload.mindmap_visual_input, cardsVisualInput: payload.cards_visual_input, noteMaxImages: payload.note_max_images, autoGenerateArtifacts: Array.isArray(payload.auto_generate_artifacts) ? payload.auto_generate_artifacts : [], chaoxingRequestDelaySeconds: payload.chaoxing_request_delay_seconds, chaoxingInitCourseDelaySeconds: payload.chaoxing_init_course_delay_seconds, bilibiliQuality: payload.bilibili_quality, outputLanguage: payload.output_language ?? "auto", runtimeCapabilities: payload.runtime_capabilities };
}

function toDurableModelJob(payload) {
  const jobId = typeof payload?.job_id === "string" ? payload.job_id.trim() : "";
  if (!jobId) throw new Error("模型准备任务未返回 job_id。");
  return { jobId, status: typeof payload.status === "string" ? payload.status : "queued" };
}

function toProviderSettings(payload) { return { llmProvider: payload.llm_provider, openaiBaseUrl: payload.openai_base_url, openaiModel: payload.openai_model, hasOpenaiApiKey: payload.has_openai_api_key, openaiApiKeyMasked: payload.openai_api_key_masked, hfEndpoint: payload.hf_endpoint, openaiApiKey: "" }; }
function subscribeProgress(path, listener, connectionErrorMessage) {
  const eventSource = new EventSource(path); let terminal = false;
  eventSource.onmessage = (event) => { const snapshot = toProgressSnapshot(JSON.parse(event.data)); listener(snapshot); if (["completed", "failed", "cancelled"].includes(snapshot.status)) { terminal = true; eventSource.close(); } };
  eventSource.onerror = () => { if (!terminal) listener({ status: "failed", stage: "failed", progress: null, detail: null, error: connectionErrorMessage }); eventSource.close(); };
  return () => { terminal = true; eventSource.close(); };
}
async function withTimeout(milliseconds, operation) { const controller = new AbortController(); const timeoutId = window.setTimeout(() => controller.abort(), milliseconds); try { return await operation(controller.signal); } finally { window.clearTimeout(timeoutId); } }

return {loadApplicationUpdateStatus,scheduleApplicationUpdate,selectLegacyMigrationSource,inspectLegacyMigration,createLegacyMigrationRun,startLegacyMigrationRun,loadLegacyMigrationRun,loadLatestLegacyMigrationRun,cancelLegacyMigrationRun,loadWorkspaceSettings,loadProviderSettings,loadProviderUsage,loadOpenaiApiKey,loadAsrApiKey,updateWorkspaceSettings,updateProviderSettings,testProviderSettings,discoverProviderModels,testAsrSettings,loadFasterWhisperModels,loadRagModels,downloadRagModel,cancelRagModelDownload,downloadFasterWhisperModel,cancelFasterWhisperModelDownload,subscribeRagModelDownloadProgress,subscribeFasterWhisperModelDownloadProgress,selectLocalMedia,relinkExternalVideo,relinkSeriesFromFolder,importLocalSeries,importLocalPlaygroundVideos,importLocalSeriesVideos,initExternalCookie,loadChaoxingStatus,initChaoxing,cancelChaoxingInit,loadChaoxingCourses,importChaoxingCourse,cancelChaoxingImport};
}
