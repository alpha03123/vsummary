import {
  appendChatSessionForScope,
  buildSeriesGenerationTaskKey,
  buildChatScopeKey,
  buildChatSessionTitleFromMessage,
  buildVideoGenerationTaskKey,
  createGenerationTaskRecord,
  createInitialWorkspaceState,
  createLibraryHomeState,
  createMindmapLoadedState,
  createNextChatSessionMeta,
  createSummaryLoadedState,
  createWelcomeChatMessages,
  createWorkspaceLoadedState,
  getChatMessagesForScope,
  getChatSessionMetaForScope,
  getContextUsageForScope,
  getGenerationTaskForKey,
  hasRecoveredChatScope,
  isGenerationSnapshotActive,
  markVideoAsReady,
  normalizeUiSettings,
  persistChatSessionIdsByScope,
  persistProcessingMode,
  removeChatSessionForScope,
  removeScopedValue,
  resolveChatSessionsForScope,
  setChatMessagesForScope,
  setChatSessionIdForScope,
  setContextUsageForScope,
  setGenerationTaskForKey,
  setRecoveredChatScope,
  updateChatSessionMetaForScope,
} from "./workspaceState";
import { applyChatStreamEvent, appendChatThreadMessage } from "./workspaceChatState";
import { PLAYGROUND_SERIES_ID } from "./workspaceControllerConstants";
import { buildVideoKey, updateVideoCardInLibrary } from "./workspaceControllerUtils";

function resolveNextSessionTitle(chatSessionListsByScope, chatBaseScopeKey, sessionId, message) {
  const currentMeta = getChatSessionMetaForScope(chatSessionListsByScope, chatBaseScopeKey, sessionId);
  const currentTitle = currentMeta?.title ?? "";
  if (
    currentTitle &&
    currentTitle !== "当前对话" &&
    !currentTitle.startsWith("新对话")
  ) {
    return currentTitle;
  }
  return buildChatSessionTitleFromMessage(message);
}

function createRunningSnapshot(detail) {
  return {
    status: "running",
    stage: "prepare",
    progress: 0,
    detail,
    error: null,
    startedAt: null,
    stageStartedAt: null,
    elapsedSeconds: 0,
    stageElapsedSeconds: 0,
    estimatedTotalSeconds: null,
    remainingSeconds: null,
  };
}

function addDownloadingKey(keys, key) {
  const nextKeys = Array.isArray(keys) ? keys : [];
  return nextKeys.includes(key) ? nextKeys : [...nextKeys, key];
}

function removeDownloadingKey(keys, key) {
  return Array.isArray(keys) ? keys.filter((item) => item !== key) : [];
}

function resolveDownloadingKey(keys) {
  return Array.isArray(keys) && keys.length ? keys[0] : null;
}

function isTerminalDownloadStatus(status) {
  return status === "completed" || status === "failed" || status === "cancelled";
}

function isActiveDownloadStatus(status) {
  return status === "running" || status === "cancelling";
}

function restoreLinkedDownloadStatus(video) {
  return {
    ...video,
    status: video.isLinked || video.status === "downloading" ? "linked" : video.status,
  };
}

function setModelDownloadForId(downloadsById, modelId, download) {
  if (!modelId) {
    return { ...(downloadsById ?? {}) };
  }
  return {
    ...(downloadsById ?? {}),
    [modelId]: download,
  };
}

function removeModelDownloadForId(downloadsById, modelId) {
  const nextDownloads = { ...(downloadsById ?? {}) };
  delete nextDownloads[modelId];
  return nextDownloads;
}

function resolveSeriesQueueStatus(snapshotStatus, currentStatus) {
  if (snapshotStatus === "cancelling") {
    return "cancelling";
  }
  if (snapshotStatus === "completed" || snapshotStatus === "failed" || snapshotStatus === "cancelled") {
    return snapshotStatus;
  }
  return currentStatus;
}

function parseSeriesCompletedCount(detail) {
  if (typeof detail !== "string") {
    return null;
  }
  const match = detail.match(/已完成\s+(\d+)\s*\/\s*\d+/);
  return match ? Number.parseInt(match[1], 10) : null;
}

function matchesCurrentGenerationSelection(state, action) {
  if (action.mode === "video") {
    return (
      state.selectedContextType === "video" &&
      state.selectedSeriesId === action.seriesId &&
      state.selectedVideoId === action.videoId
    );
  }
  if (action.mode === "series") {
    return (
      state.selectedContextType === "series" &&
      state.selectedSeriesId === action.seriesId
    );
  }
  return false;
}

function isTerminalGenerationStatus(status) {
  return status === "completed" || status === "failed" || status === "cancelled";
}

function matchesSeriesQueueRun(queue, action) {
  if (queue?.seriesId !== action.seriesId) {
    return false;
  }
  if (queue.runId != null) {
    return action.runId === queue.runId;
  }
  return action.runId == null;
}

function isStaleSeriesRunAction(state, action) {
  return (
    action.mode === "series" &&
    state.seriesGenerationQueue?.seriesId === action.seriesId &&
    state.seriesGenerationQueue.runId != null &&
    action.runId !== state.seriesGenerationQueue.runId
  );
}

export { createInitialWorkspaceState };

function reconcileDurableProgress(state, action) {
  const existing = state.generationTasksByKey?.[action.taskKey];
  if (!action.jobId || action.jobId !== existing?.jobId) return action;
  const previous = existing.snapshot;
  const incoming = action.snapshot;
  if (Number.isInteger(previous?.sequence) && Number.isInteger(incoming?.sequence)
      && incoming.sequence < previous.sequence) return null;
  if (isTerminalGenerationStatus(previous?.status) && isGenerationSnapshotActive(incoming)) return null;
  const progress = typeof previous?.progress === "number"
    ? Math.max(previous.progress, incoming?.progress ?? 0) : incoming?.progress;
  return {...action, progress, snapshot: {...incoming, progress,
    startedAt: incoming?.startedAt ?? previous?.startedAt}};
}

export function workspaceReducer(state, action) {
  if (action.selection && (
    action.selection.seriesId !== state.selectedSeriesId ||
    action.selection.videoId !== state.selectedVideoId ||
    action.selection.context !== state.selectedContextType ||
    ("revision" in action.selection && action.selection.revision !== state.selectionRevision)
  )) return state;
  const next = reduceWorkspace(state, action);
  if (next.selectedSeriesId === state.selectedSeriesId && next.selectedVideoId === state.selectedVideoId &&
      next.selectedContextType === state.selectedContextType) return next;
  return {
    ...next,
    selectionRevision: (state.selectionRevision ?? 0) + 1,
    generatingMindmapKey: null, generatingSeriesMindmap: false, mindmapGenerationProgress: null,
    knowledgeCardsGenerating: false, knowledgeCardsGenerationProgress: null, knowledgeCardsLoading: false,
    generatingAiSummary: false, savingNote: false,
  };
}

function reduceWorkspace(state, action) {
  switch (action.type) {
    case "processing_mode_changed":
      persistProcessingMode(action.mode, state.preferenceStorage);
      return {
        ...state,
        processingMode: action.mode,
      };
    case "workspace_loaded":
      return createWorkspaceLoadedState(action.library, state);
    case "backend_health_ready":
      return {
        ...state,
        backendReady: true,
        error: "",
      };
    case "library_home_selected":
      return createLibraryHomeState(state.library, state);
    case "workspace_settings_loaded":
      return {
        ...state,
        ui: normalizeUiSettings({
          ...state.ui,
          ...action.settings,
        }),
      };
    case "workspace_setting_edited":
      return {
        ...state,
        ui: {
          ...state.ui,
          [action.key]: action.value,
        },
      };
    case "provider_settings_loaded":
      return {
        ...state,
        ui: normalizeUiSettings({
          ...state.ui,
          ...action.settings,
        }),
      };
    case "provider_usage_loading_started":
      return {
        ...state,
        providerUsageRange: action.range,
        providerUsageLoading: true,
        providerUsageError: "",
      };
    case "provider_usage_range_changed":
      return {
        ...state,
        providerUsageRange: action.range,
      };
    case "provider_usage_loaded":
      return {
        ...state,
        providerUsageRange: action.range,
        providerUsage: action.usage,
        providerUsageLoading: false,
        providerUsageError: "",
      };
    case "provider_usage_load_failed":
      return {
        ...state,
        providerUsageLoading: false,
        providerUsageError: action.message,
      };
    case "faster_whisper_models_loading_started":
      return {
        ...state,
        fasterWhisperModelsLoading: true,
      };
    case "faster_whisper_model_download_started":
      {
        const modelDownloadsById = setModelDownloadForId(state.modelDownloadsById, action.modelId, {
          status: "running",
          progress: 0,
          error: null,
        });
        return {
        ...state,
        modelDownloadsById,
        downloadingModelId: action.modelId,
        modelDownloadStatus: "running",
        modelDownloadProgress: 0,
        modelDownloadErrorModelId: null,
        modelDownloadError: null,
        fasterWhisperModelsLoading: false,
        error: "",
      };
      }
    case "faster_whisper_model_download_cancel_requested":
      {
        const currentDownload = state.modelDownloadsById?.[action.modelId] ?? {};
        const modelDownloadsById = setModelDownloadForId(state.modelDownloadsById, action.modelId, {
          status: "cancelling",
          progress: typeof currentDownload.progress === "number" ? currentDownload.progress : state.modelDownloadProgress,
          error: null,
        });
        return {
        ...state,
        modelDownloadsById,
        downloadingModelId: action.modelId,
        modelDownloadStatus: "cancelling",
        modelDownloadProgress: typeof currentDownload.progress === "number" ? currentDownload.progress : state.modelDownloadProgress,
        modelDownloadErrorModelId: null,
        modelDownloadError: null,
      };
      }
    case "faster_whisper_model_download_progress_updated":
      {
        const status = action.status ?? state.modelDownloadsById?.[action.modelId]?.status ?? state.modelDownloadStatus;
        const progress = action.progress == null ? null : Math.max(0, Math.min(100, action.progress));
        const isTerminal = isTerminalDownloadStatus(status);
        const modelDownloadsById = isTerminalDownloadStatus(status)
          ? removeModelDownloadForId(state.modelDownloadsById, action.modelId)
          : setModelDownloadForId(state.modelDownloadsById, action.modelId, {
              status,
              progress,
              error: null,
            });
        return {
        ...state,
        modelDownloadsById,
        downloadingModelId: isTerminal ? null : action.modelId,
        modelDownloadStatus: isTerminal ? null : status,
        modelDownloadProgress: isTerminal ? null : progress,
        modelDownloadErrorModelId: null,
        modelDownloadError: null,
      };
      }
    case "faster_whisper_model_download_failed":
      {
        const modelDownloadsById = setModelDownloadForId(state.modelDownloadsById, action.modelId, {
          status: "failed",
          progress: null,
          error: action.message,
        });
        return {
        ...state,
        modelDownloadsById,
        downloadingModelId: null,
        modelDownloadStatus: "failed",
        modelDownloadProgress: null,
        modelDownloadErrorModelId: action.modelId,
        modelDownloadError: action.message,
        fasterWhisperModelsLoading: false,
      };
      }
    case "faster_whisper_model_download_failure_cleared":
      {
        const modelDownloadsById = state.modelDownloadsById?.[action.modelId]?.status === "failed"
          ? removeModelDownloadForId(state.modelDownloadsById, action.modelId)
          : state.modelDownloadsById;
        return state.modelDownloadStatus === "failed" && state.modelDownloadErrorModelId === action.modelId
          ? {
              ...state,
              modelDownloadsById,
              modelDownloadStatus: null,
              modelDownloadProgress: null,
              modelDownloadErrorModelId: null,
              modelDownloadError: null,
            }
          : {
              ...state,
              modelDownloadsById,
            };
      }
    case "faster_whisper_models_loaded":
      {
        const refreshedDownloadsById = Object.fromEntries(
          action.models
            .filter((model) => isActiveDownloadStatus(model.status))
            .map((model) => [model.id, {
              status: model.status,
              progress: typeof model.progress === "number" ? model.progress : null,
              error: null,
            }]),
        );
        const runningDownloadsById = Object.fromEntries(
          Object.entries(state.modelDownloadsById ?? {})
            .filter(([, download]) => isActiveDownloadStatus(download?.status)),
        );
      return {
        ...state,
        fasterWhisperModels: action.models,
        fasterWhisperModelsLoading: false,
        downloadingModelId: null,
        modelDownloadsById: {
          ...runningDownloadsById,
          ...refreshedDownloadsById,
        },
        modelDownloadStatus: null,
        modelDownloadProgress: null,
        modelDownloadErrorModelId: null,
        modelDownloadError: null,
      };
      }
    case "rag_models_loading_started":
      return {
        ...state,
        ragModelsLoading: true,
      };
    case "rag_model_download_started":
      {
        const downloadingRagModelKeys = addDownloadingKey(state.downloadingRagModelKeys, action.modelKey);
        return {
        ...state,
        downloadingRagModelKeys,
        downloadingRagModelKey: resolveDownloadingKey(downloadingRagModelKeys),
        ragModelsLoading: true,
        ragModels: state.ragModels.map((model) => model.key === action.modelKey
          ? {
            ...model,
            status: "running",
            progress: 0,
            error: null,
          }
          : model),
        error: "",
      };
      }
    case "rag_model_download_progress_updated":
      {
        const downloadingRagModelKeys = isTerminalDownloadStatus(action.status)
          ? removeDownloadingKey(state.downloadingRagModelKeys, action.modelKey)
          : addDownloadingKey(state.downloadingRagModelKeys, action.modelKey);
        return {
        ...state,
        downloadingRagModelKeys,
        downloadingRagModelKey: resolveDownloadingKey(downloadingRagModelKeys),
        ragModelsLoading: false,
        ragModels: state.ragModels.map((model) => model.key === action.modelKey
          ? {
            ...model,
            status: action.status ?? model.status,
            progress: action.progress == null ? null : Math.max(0, Math.min(100, action.progress)),
            detail: action.detail ?? model.detail,
            error: action.error ?? model.error,
          }
          : model),
      };
      }
    case "rag_model_download_cancel_requested":
      return {
        ...state,
        ragModels: state.ragModels.map((model) => model.key === action.modelKey
          ? {
            ...model,
            status: "cancelling",
            error: null,
          }
          : model),
      };
    case "rag_model_download_failed":
      {
        const downloadingRagModelKeys = removeDownloadingKey(state.downloadingRagModelKeys, action.modelKey);
        return {
        ...state,
        downloadingRagModelKeys,
        downloadingRagModelKey: resolveDownloadingKey(downloadingRagModelKeys),
        ragModelsLoading: false,
        ragModels: state.ragModels.map((model) => model.key === action.modelKey
          ? {
            ...model,
            status: "failed",
            progress: null,
            error: action.message,
          }
          : model),
      };
      }
    case "rag_model_download_failure_cleared":
      return {
        ...state,
        ragModels: state.ragModels.map((model) => model.key === action.modelKey && model.status === "failed"
          ? {
              ...model,
              status: "idle",
              progress: null,
              detail: null,
              error: null,
            }
          : model),
      };
    case "rag_models_loaded":
      {
        const downloadingRagModelKeys = action.models
          .filter((model) => isActiveDownloadStatus(model.status))
          .map((model) => model.key);
      return {
        ...state,
        ragModels: action.models,
        ragModelsLoading: false,
        downloadingRagModelKeys,
        downloadingRagModelKey: resolveDownloadingKey(downloadingRagModelKeys),
      };
      }
    case "note_save_failed":
      return { ...state, savingNote: false, error: action.message };
    case "content_refresh_failed":
      return { ...state, error: action.message };
    case "knowledge_cards_generation_failed":
      return { ...state, knowledgeCardsLoading: false, knowledgeCardsGenerating: false,
        knowledgeCardsGenerationProgress: null, error: action.message };
    case "mindmap_generation_failed":
      return { ...state, generatingMindmapKey: null, mindmapLoading: false,
        mindmapGenerationProgress: null, error: action.message };
    case "series_mindmap_generation_failed":
      return { ...state, generatingSeriesMindmap: false, seriesMindmapLoading: false,
        mindmapGenerationProgress: null, error: action.message };
    case "load_failed":
      return {
        ...state,
        loading: false,
        toolsLoading: false,
        summaryLoading: false,
        mindmapLoading: false,
        knowledgeCardsLoading: false,
        knowledgeCardsGenerating: false,
        knowledgeCardsGenerationProgress: null,
        notesLoading: false,
        savingNote: false,
        generatingVideoKey: null,
        generatingSeriesId: null,
        generationMode: null,
        generatingMindmapKey: null,
        seriesMindmapLoading: false,
        generatingSeriesMindmap: false,
        generationProgress: null,
        generationSnapshot: null,
        downloadingVideoKey: null,
        videoDownloadProgress: null,
        contextUsageLoading: false,
        aiSummaryLoading: false,
        error: action.message,
        fasterWhisperModelsLoading: false,
        ragModelsLoading: false,
      };
    case "error_cleared":
      return {
        ...state,
        error: "",
        videoDownloadError: null,
        videoDownloadErrorKey: null,
      };
    case "series_selected": {
      const chatBaseScopeKey = buildChatScopeKey("series", action.seriesId, null);
      const chatSessionScope = resolveChatSessionsForScope(
        state.chatSessionIdsByScope,
        state.chatSessionListsByScope,
        chatBaseScopeKey,
      );
      persistChatSessionIdsByScope(chatSessionScope.chatSessionIdsByScope, chatSessionScope.chatSessionListsByScope, state.preferenceStorage);
      const chatScopeKey = chatSessionScope.activeSessionId;
      return {
        ...state,
        tools: null,
        selectedSeriesId: action.seriesId,
        selectedVideoId: null,
        selectedContextType: "series",
        summary: null,
        mindmap: null,
        knowledgeCards: null,
        knowledgeCardsFeedback: null,
        notes: null,
        selectedChapterId: null,
        selectedNodeId: null,
        playerSeekRequest: null,
        // A transcript jump belongs to the scope it was requested in, not the next one opened.
        citationFocus: null,
        generationProgress: null,
        generationSnapshot: null,
        generatingSeriesId: null,
        generationMode: null,
        chatBaseScopeKey,
        chatScopeKey,
        chatSessionIdsByScope: chatSessionScope.chatSessionIdsByScope,
        chatSessionListsByScope: chatSessionScope.chatSessionListsByScope,
        chatMessages: getChatMessagesForScope(state.chatThreads, chatScopeKey),
        chatPending: false,
        contextUsage: getContextUsageForScope(state.contextUsageByScope, chatScopeKey),
        contextUsageLoading: false,
      };
    }
    case "playground_selected":
      return {
        ...state,
        error: "",
        selectedSeriesId: action.seriesId ?? PLAYGROUND_SERIES_ID,
        selectedVideoId: null,
        selectedContextType: "playground",
        tools: null,
        summary: null,
        mindmap: null,
        knowledgeCards: null,
        knowledgeCardsFeedback: null,
        notes: null,
        selectedChapterId: null,
        selectedNodeId: null,
        playerSeekRequest: null,
        // A transcript jump belongs to the scope it was requested in, not the next one opened.
        citationFocus: null,
        generationProgress: null,
        generationSnapshot: null,
        generatingSeriesId: null,
        generationMode: null,
        downloadingVideoKey: null,
        videoDownloadProgress: null,
        chatBaseScopeKey: null,
        chatScopeKey: null,
        chatMessages: [],
        chatPending: false,
        chatRecoveryLoading: false,
        contextUsage: null,
        contextUsageLoading: false,
      };
    case "video_selected": {
      if (
        state.selectedContextType === "video" &&
        state.selectedSeriesId === action.seriesId &&
        state.selectedVideoId === action.videoId
      ) {
        return state;
      }
      const chatBaseScopeKey = buildChatScopeKey("video", action.seriesId, action.videoId);
      const chatSessionScope = resolveChatSessionsForScope(
        state.chatSessionIdsByScope,
        state.chatSessionListsByScope,
        chatBaseScopeKey,
      );
      persistChatSessionIdsByScope(chatSessionScope.chatSessionIdsByScope, chatSessionScope.chatSessionListsByScope, state.preferenceStorage);
      const chatScopeKey = chatSessionScope.activeSessionId;
      return {
        ...state,
        selectedSeriesId: action.seriesId,
        selectedVideoId: action.videoId,
        selectedContextType: "video",
        tools: null,
        aiSummary: null,
        generatingAiSummary: false,
        summary: null,
        mindmap: null,
        knowledgeCards: null,
        knowledgeCardsFeedback: null,
        notes: null,
        selectedChapterId: null,
        selectedNodeId: null,
        playerSeekRequest: Number.isFinite(action.seek?.seconds) ? {
          seconds: action.seek.seconds,
          endSeconds: action.seek.endSeconds ?? null,
          query: "",
          matchedText: "",
          chapterTitle: action.seek.chapterTitle ?? "",
          requestId: `${Date.now()}-${action.videoId}`,
          reveal: true,
        } : null,
        // A transcript jump belongs to the scope it was requested in, not the next one opened.
        citationFocus: null,
        generationProgress: null,
        generationSnapshot: null,
        generatingSeriesId: null,
        generationMode: null,
        downloadingVideoKey: null,
        videoDownloadProgress: null,
        chatBaseScopeKey,
        chatScopeKey,
        chatSessionIdsByScope: chatSessionScope.chatSessionIdsByScope,
        chatSessionListsByScope: chatSessionScope.chatSessionListsByScope,
        chatMessages: getChatMessagesForScope(state.chatThreads, chatScopeKey),
        chatPending: false,
        contextUsage: getContextUsageForScope(state.contextUsageByScope, chatScopeKey),
        contextUsageLoading: false,
      };
    }
    case "citation_focus_requested":
      return {
        ...state,
        citationFocus: action.focus,
      };
    case "overview_focus_requested":
      return {
        ...state,
        citationFocus: {
          seconds: action.seconds,
          requestId: action.requestId,
        },
        error: "",
      };
    case "series_context_selected": {
      const chatBaseScopeKey = buildChatScopeKey("series", state.selectedSeriesId, null);
      const chatSessionScope = resolveChatSessionsForScope(
        state.chatSessionIdsByScope,
        state.chatSessionListsByScope,
        chatBaseScopeKey,
      );
      persistChatSessionIdsByScope(chatSessionScope.chatSessionIdsByScope, chatSessionScope.chatSessionListsByScope, state.preferenceStorage);
      const chatScopeKey = chatSessionScope.activeSessionId;
      return {
        ...state,
        selectedContextType: "series",
        selectedVideoId: null,
        tools: null,
        summary: null,
        mindmap: null,
        knowledgeCards: null,
        knowledgeCardsFeedback: null,
        notes: null,
        selectedChapterId: null,
        selectedNodeId: null,
        playerSeekRequest: null,
        // A transcript jump belongs to the scope it was requested in, not the next one opened.
        citationFocus: null,
        generationProgress: null,
        generationSnapshot: null,
        downloadingVideoKey: null,
        videoDownloadProgress: null,
        chatBaseScopeKey,
        chatScopeKey,
        chatSessionIdsByScope: chatSessionScope.chatSessionIdsByScope,
        chatSessionListsByScope: chatSessionScope.chatSessionListsByScope,
        chatMessages: getChatMessagesForScope(state.chatThreads, chatScopeKey),
        chatPending: false,
        contextUsage: getContextUsageForScope(state.contextUsageByScope, chatScopeKey),
        contextUsageLoading: false,
      };
    }
    case "tools_loading_started":
      return {
        ...state,
        toolsLoading: true,
        error: "",
      };
    case "tools_loaded":
      return {
        ...state,
        tools: action.tools,
        toolsLoading: false,
        error: "",
      };
    case "video_generation_content_refreshed": {
      const isCurrentVideo =
        state.selectedContextType === "video" &&
        state.selectedSeriesId === action.seriesId &&
        state.selectedVideoId === action.videoId;
      return {
        ...state,
        library: action.library,
        tools: isCurrentVideo ? action.tools : state.tools,
        toolsLoading: isCurrentVideo ? false : state.toolsLoading,
        summary: isCurrentVideo ? action.summary : state.summary,
        summaryLoading: isCurrentVideo ? false : state.summaryLoading,
        aiSummary: isCurrentVideo ? action.aiSummary : state.aiSummary,
        aiSummaryLoading: isCurrentVideo ? false : state.aiSummaryLoading,
        generatingAiSummary: isCurrentVideo ? false : state.generatingAiSummary,
      };
    }
    case "summary_loading_started":
      return {
        ...state,
        summaryLoading: true,
        error: "",
      };
    case "summary_loaded":
      return createSummaryLoadedState(action.summary, {
        ...state,
        error: "",
      });
    case "summary_cleared":
      return {
        ...state,
        summary: null,
        summaryLoading: false,
        selectedChapterId: null,
      };
    case "mindmap_loading_started":
      return {
        ...state,
        mindmapLoading: true,
        error: "",
      };
    case "mindmap_loaded":
      return createMindmapLoadedState(action.mindmap, {
        ...state,
        error: "",
      });
    case "mindmap_cleared":
      return {
        ...state,
        mindmap: null,
        mindmapLoading: false,
        selectedNodeId: null,
      };
    case "knowledge_cards_loading_started":
      return {
        ...state,
        knowledgeCardsLoading: true,
        knowledgeCardsGenerating: false,
        knowledgeCardsGenerationProgress: null,
        error: "",
      };
    case "knowledge_cards_generation_started":
      return {
        ...state,
        knowledgeCardsLoading: true,
        knowledgeCardsGenerating: true,
        knowledgeCardsGenerationProgress: {
          ...createRunningSnapshot("正在准备生成知识卡片"),
          startedAt: action.startedAt,
        },
        knowledgeCardsFeedback: null,
        error: "",
      };
    case "knowledge_cards_generation_progress_updated":
      return {
        ...state,
        knowledgeCardsGenerationProgress: {
          ...action.snapshot,
          startedAt: action.snapshot.startedAt ?? state.knowledgeCardsGenerationProgress?.startedAt,
        },
      };
    case "knowledge_cards_loaded":
      return {
        ...state,
        knowledgeCards: action.cards,
        knowledgeCardsLoading: false,
        knowledgeCardsGenerating: false,
        knowledgeCardsGenerationProgress: null,
        knowledgeCardsFeedback:
          action.feedbackMessage == null
            ? state.knowledgeCardsFeedback
            : {
              tone: action.feedbackTone ?? "success",
              message: action.feedbackMessage,
            },
        tools: state.tools == null
          ? state.tools
          : {
            ...state.tools,
            knowledgeCards: {
              ...state.tools.knowledgeCards,
              available: true,
              generated: true,
              status: "ready",
            },
          },
      };
    case "knowledge_cards_cleared":
      return {
        ...state,
        knowledgeCards: null,
        knowledgeCardsLoading: false,
        knowledgeCardsGenerating: false,
        knowledgeCardsGenerationProgress: null,
        knowledgeCardsFeedback: null,
      };
    case "knowledge_cards_feedback_cleared":
      return {
        ...state,
        knowledgeCardsFeedback: null,
      };
    case "notes_loading_started":
      return {
        ...state,
        notesLoading: true,
        error: "",
      };
    case "notes_loaded":
      return {
        ...state,
        notes: action.notes,
        notesLoading: false,
        error: "",
      };
    case "notes_cleared":
      return {
        ...state,
        notes: null,
        notesLoading: false,
      };
    case "note_save_started":
      return {
        ...state,
        savingNote: true,
        error: "",
      };
    case "ai_summary_loading_started":
      return { ...state, aiSummaryLoading: true, error: "" };
    case "ai_summary_loaded":
      return { ...state, aiSummary: action.summary, aiSummaryLoading: false, generatingAiSummary: false, error: "" };
    case "ai_summary_cleared":
      return { ...state, aiSummary: null, aiSummaryLoading: false, generatingAiSummary: false };
    case "ai_summary_generation_started":
      return { ...state, generatingAiSummary: true, error: "" };
    case "ai_summary_generation_failed":
      return { ...state, generatingAiSummary: false, aiSummaryLoading: false, error: action.message };
    case "note_created":
      return {
        ...state,
        savingNote: false,
        notes: state.notes == null
          ? {
            seriesId: action.seriesId,
            videoId: action.videoId,
            title: action.videoTitle,
            notes: [action.note],
          }
          : {
            ...state.notes,
            notes: [action.note, ...state.notes.notes],
          },
      };
    case "note_updated":
      return {
        ...state,
        savingNote: false,
        notes: state.notes == null
          ? state.notes
          : {
            ...state.notes,
            notes: state.notes.notes.map((note) => (note.id === action.note.id ? action.note : note)),
          },
      };
    case "note_deleted":
      return {
        ...state,
        savingNote: false,
        notes: state.notes == null
          ? state.notes
          : {
            ...state.notes,
            notes: state.notes.notes.filter((note) => note.id !== action.noteId),
          },
      };
    case "chapter_selected":
      return {
        ...state,
        selectedChapterId: action.chapterId,
      };
    case "node_selected":
      return {
        ...state,
        selectedNodeId: action.nodeId,
        selectedChapterId: action.chapterId ?? state.selectedChapterId,
      };
    case "player_seek_requested":
      return {
        ...state,
        playerSeekRequest: {
          seconds: action.seconds,
          endSeconds: action.endSeconds ?? null,
          query: action.query ?? "",
          matchedText: action.matchedText ?? "",
          chapterTitle: action.chapterTitle ?? "",
          requestId: action.requestId,
          // Asks the page to open the player if no preview panel is showing.
          ...(action.reveal === true ? { reveal: true } : {}),
        },
      };
    case "chat_drawer_toggled":
      return { ...state, chatDrawerOpen: !state.chatDrawerOpen };
    case "chat_drawer_opened":
      return { ...state, chatDrawerOpen: true };
    case "chat_drawer_closed":
      return { ...state, chatDrawerOpen: false };
    case "settings_panel_toggled":
      return {
        ...state,
        settingsPanelOpen: !state.settingsPanelOpen,
        settingsPanelInitialTab: "general",
      };
    case "settings_panel_opened":
      return {
        ...state,
        settingsPanelOpen: true,
        settingsPanelInitialTab: action.initialTab ?? "general",
      };
    case "chat_request_started": {
      const nextState = appendChatThreadMessage(state, action.chatScopeKey, {
        id: action.userMessageId,
        role: "user",
        content: action.message,
        meta: "你 • 刚刚",
      }, true);
      const nextSessionListsByScope = updateChatSessionMetaForScope(
        nextState.chatSessionListsByScope,
        nextState.chatBaseScopeKey,
        action.chatScopeKey,
        {
          title: resolveNextSessionTitle(nextState.chatSessionListsByScope, nextState.chatBaseScopeKey, action.chatScopeKey, action.message),
          updatedAt: Date.now(),
        },
      );
      persistChatSessionIdsByScope(nextState.chatSessionIdsByScope, nextSessionListsByScope, state.preferenceStorage);
      return {
        ...nextState,
        chatSessionListsByScope: nextSessionListsByScope,
      };
    }
    case "chat_stream_event_received":
      return applyChatStreamEvent(state, action.chatScopeKey, action.requestId, action.event);
    case "chat_response_received":
      return appendChatThreadMessage(state, action.chatScopeKey, {
        id: action.assistantMessageId,
        role: "assistant",
        content: action.message,
        meta: action.meta ?? "助手 • 刚刚",
      }, false);
    case "chat_tool_trace_recorded":
      return appendChatThreadMessage(state, action.chatScopeKey, {
        id: action.messageId,
        role: "assistant",
        kind: "tool-trace",
        content: action.summary,
        toolTrace: {
          steps: action.steps,
          durationMs: action.durationMs,
        },
        meta: action.meta ?? "助手 • 工具调用",
      }, true);
    case "settings_panel_closed":
      return {
        ...state,
        settingsPanelOpen: false,
      };
    case "usage_page_opened":
      return {
        ...state,
        usagePageOpen: true,
      };
    case "usage_page_closed":
      return {
        ...state,
        usagePageOpen: false,
      };
    case "generation_started":
      return {
        ...state,
        generatingVideoKey: action.videoKey,
        generatingSeriesId: null,
        generationMode: "video",
        generationProgress: 0,
        generationSnapshot: createRunningSnapshot("任务已开始"),
        generationTasksByKey: setGenerationTaskForKey(
          state.generationTasksByKey,
          createGenerationTaskRecord({
            taskKey: buildVideoGenerationTaskKey(action.seriesId, action.videoId),
            mode: "video",
            seriesId: action.seriesId,
            videoId: action.videoId,
            snapshot: createRunningSnapshot("任务已开始"),
          }),
        ),
        error: "",
      };
    case "video_generation_cancelling": {
      const taskKey = buildVideoGenerationTaskKey(action.seriesId, action.videoId);
      const existing = state.generationTasksByKey?.[taskKey];
      if (!existing) return state;
      return {
        ...state,
        generationTasksByKey: setGenerationTaskForKey(
          state.generationTasksByKey,
          createGenerationTaskRecord({
            ...existing,
            snapshot: { ...(existing.snapshot ?? {}), status: "cancelling", detail: "正在停止当前任务" },
          }),
        ),
      };
    }
    case "series_generation_queue_started":
      return {
        ...state,
        seriesGenerationQueue: {
          runId: action.runId ?? null,
          seriesId: action.seriesId,
          total: action.total,
          completed: 0,
          currentIndex: 0,
          currentVideoId: null,
          currentVideoTitle: null,
          activeVideos: [],
          downloadVideoId: null,
          downloadVideoTitle: null,
          detail: `已完成 0/${action.total}`,
          status: "running",
        },
        error: "",
      };
    case "series_generation_queue_item_started":
      return {
        ...state,
        seriesGenerationQueue:
          !matchesSeriesQueueRun(state.seriesGenerationQueue, action)
            ? state.seriesGenerationQueue
            : {
                ...state.seriesGenerationQueue,
                currentIndex: action.currentIndex,
                currentVideoId: action.videoId,
                currentVideoTitle: action.videoTitle,
                activeVideos: [
                  ...(state.seriesGenerationQueue.activeVideos ?? []).filter((video) => video.id !== action.videoId),
                  { id: action.videoId, title: action.videoTitle, index: action.currentIndex },
                ],
                status: "running",
              },
      };
    case "series_generation_queue_item_finished":
      return {
        ...state,
        seriesGenerationQueue:
          !matchesSeriesQueueRun(state.seriesGenerationQueue, action)
            ? state.seriesGenerationQueue
            : {
                ...state.seriesGenerationQueue,
                activeVideos: (state.seriesGenerationQueue.activeVideos ?? []).filter(
                  (video) => video.id !== action.videoId,
                ),
              },
      };
    case "series_generation_queue_item_completed":
      return {
        ...state,
        seriesGenerationQueue:
          !matchesSeriesQueueRun(state.seriesGenerationQueue, action)
            ? state.seriesGenerationQueue
            : {
                ...state.seriesGenerationQueue,
                completed: Math.min(state.seriesGenerationQueue.total, state.seriesGenerationQueue.completed + 1),
              },
      };
    case "series_generation_queue_detail_updated":
      return {
        ...state,
        seriesGenerationQueue:
          !matchesSeriesQueueRun(state.seriesGenerationQueue, action)
            ? state.seriesGenerationQueue
            : {
                ...state.seriesGenerationQueue,
                detail: action.detail,
              },
      };
    case "series_generation_queue_download_started":
      return {
        ...state,
        seriesGenerationQueue:
          !matchesSeriesQueueRun(state.seriesGenerationQueue, action)
            ? state.seriesGenerationQueue
            : {
                ...state.seriesGenerationQueue,
                downloadVideoId: action.videoId,
                downloadVideoTitle: action.videoTitle,
                detail: action.detail,
              },
      };
    case "series_generation_queue_download_finished":
      return {
        ...state,
        seriesGenerationQueue:
          !matchesSeriesQueueRun(state.seriesGenerationQueue, action)
            ? state.seriesGenerationQueue
            : {
                ...state.seriesGenerationQueue,
                downloadVideoId:
                  state.seriesGenerationQueue.downloadVideoId === action.videoId
                    ? null
                    : state.seriesGenerationQueue.downloadVideoId,
                downloadVideoTitle:
                  state.seriesGenerationQueue.downloadVideoId === action.videoId
                    ? null
                    : state.seriesGenerationQueue.downloadVideoTitle,
              },
      };
    case "series_generation_queue_cancelling":
      return {
        ...state,
        seriesGenerationQueue:
          !matchesSeriesQueueRun(state.seriesGenerationQueue, action)
            ? state.seriesGenerationQueue
            : {
                ...state.seriesGenerationQueue,
                status: "cancelling",
              },
      };
    case "series_generation_queue_finished":
      {
        const downloadVideoId = state.seriesGenerationQueue?.downloadVideoId ?? null;
        const clearDownloadState =
          matchesSeriesQueueRun(state.seriesGenerationQueue, action) &&
          action.status === "cancelled" &&
          downloadVideoId != null;
        return {
        ...state,
        downloadingVideoKey: clearDownloadState ? null : state.downloadingVideoKey,
        videoDownloadProgress: clearDownloadState ? null : state.videoDownloadProgress,
        library: clearDownloadState
          ? updateVideoCardInLibrary(
              state.library,
              action.seriesId,
              downloadVideoId,
              (video) => ({
                ...video,
                status: video.isLinked ? "linked" : video.status,
              }),
            )
          : state.library,
        seriesGenerationQueue:
          !matchesSeriesQueueRun(state.seriesGenerationQueue, action)
            ? state.seriesGenerationQueue
            : {
                ...state.seriesGenerationQueue,
                status: action.status ?? "completed",
                currentVideoId: null,
                currentVideoTitle: null,
                downloadVideoId: null,
                downloadVideoTitle: null,
                detail: action.detail ?? state.seriesGenerationQueue.detail,
              },
        };
      }
    case "series_generation_started":
      return {
        ...state,
        generatingSeriesId: action.seriesId,
        generatingVideoKey: null,
        generationMode: "series",
        generationProgress: 0,
        generationSnapshot: createRunningSnapshot("系列任务已开始"),
        generationTasksByKey: setGenerationTaskForKey(
          state.generationTasksByKey,
          createGenerationTaskRecord({
            taskKey: buildSeriesGenerationTaskKey(action.seriesId),
            mode: "series",
            seriesId: action.seriesId,
            runId: action.runId ?? null,
            snapshot: createRunningSnapshot("系列任务已开始"),
          }),
        ),
        error: "",
      };
    case "generation_progress_updated":
      {
        action = reconcileDurableProgress(state, action);
        if (!action) return state;
        const boundedProgress = action.progress == null ? null : Math.max(0, Math.min(100, action.progress));
        const isCurrentSelection = matchesCurrentGenerationSelection(state, action);
        const isTerminal = isTerminalGenerationStatus(action.snapshot?.status);
        if (isStaleSeriesRunAction(state, action)) {
          return state;
        }
        const nextState = {
          ...state,
          generatingVideoKey:
            isCurrentSelection && isTerminal && action.mode === "video"
              ? null
              : state.generatingVideoKey,
          generatingSeriesId:
            isCurrentSelection && isTerminal && action.mode === "series"
              ? null
              : state.generatingSeriesId,
          generationMode:
            isCurrentSelection && isTerminal
              ? null
              : state.generationMode,
          generationProgress:
            isCurrentSelection && isTerminal ? null : boundedProgress,
          generationSnapshot:
            isCurrentSelection && isTerminal ? null : action.snapshot,
          generationTasksByKey: setGenerationTaskForKey(
            state.generationTasksByKey,
            createGenerationTaskRecord({
              taskKey: action.taskKey,
              mode: action.mode,
              seriesId: action.seriesId,
              videoId: action.videoId ?? null,
              runId: action.runId ?? null,
              jobId: action.jobId ?? null,
              snapshot: action.snapshot,
              subscriptionActive: action.subscriptionActive ?? false,
            }),
          ),
        };
        if (action.mode !== "series" || !matchesSeriesQueueRun(state.seriesGenerationQueue, action)) {
          return nextState;
        }
        const total = state.seriesGenerationQueue.total;
        const completedFromDetail = parseSeriesCompletedCount(action.snapshot?.detail);
        const completed = completedFromDetail == null
          ? state.seriesGenerationQueue.completed
          : Math.min(total, completedFromDetail);
        return {
          ...nextState,
          seriesGenerationQueue: {
            ...state.seriesGenerationQueue,
            completed,
            detail: `已完成 ${completed}/${total}`,
            status: resolveSeriesQueueStatus(action.snapshot?.status, state.seriesGenerationQueue.status),
            currentVideoId: isTerminal ? null : state.seriesGenerationQueue.currentVideoId,
            currentVideoTitle: isTerminal ? null : state.seriesGenerationQueue.currentVideoTitle,
            downloadVideoId: isTerminal ? null : state.seriesGenerationQueue.downloadVideoId,
            downloadVideoTitle: isTerminal ? null : state.seriesGenerationQueue.downloadVideoTitle,
          },
        };
      }
    case "generation_status_loaded":
      {
        action = reconcileDurableProgress(state, action);
        if (!action) return state;
        const existing = state.generationTasksByKey?.[action.taskKey];
        if (existing?.snapshot?.status === "failed" && action.snapshot?.status === "idle") {
          return state;
        }
        if (isGenerationSnapshotActive(existing?.snapshot) && action.snapshot?.status === "idle" && !action.jobId) {
          return state;
        }
        const isTerminal = isTerminalGenerationStatus(action.snapshot?.status);
        const isCurrentSelection = matchesCurrentGenerationSelection(state, action);
        if (isStaleSeriesRunAction(state, action)) {
          return state;
        }
        return {
          ...state,
          generatingVideoKey:
            isTerminal && isCurrentSelection && action.mode === "video"
              ? null
              : state.generatingVideoKey,
          generatingSeriesId:
            isTerminal && isCurrentSelection && action.mode === "series"
              ? null
              : state.generatingSeriesId,
          generationMode:
            isTerminal && isCurrentSelection ? null : state.generationMode,
          generationProgress:
            isTerminal && isCurrentSelection ? null : state.generationProgress,
          generationSnapshot:
            isTerminal && isCurrentSelection ? null : state.generationSnapshot,
          seriesGenerationQueue:
            action.mode === "series" &&
            matchesSeriesQueueRun(state.seriesGenerationQueue, action) &&
            isTerminal
              ? {
                  ...state.seriesGenerationQueue,
                  status: action.snapshot?.status ?? state.seriesGenerationQueue.status,
                  currentVideoId: null,
                  currentVideoTitle: null,
                }
              : state.seriesGenerationQueue,
          generationTasksByKey: setGenerationTaskForKey(
            state.generationTasksByKey,
            createGenerationTaskRecord({
              taskKey: action.taskKey,
              mode: action.mode,
              seriesId: action.seriesId,
              videoId: action.videoId ?? null,
              runId: action.runId ?? null,
              jobId: action.jobId ?? existing?.jobId ?? null,
              snapshot: action.snapshot,
              subscriptionActive: Boolean(action.subscriptionActive),
            }),
          ),
        };
      }
    case "generation_cancelled":
      if (isStaleSeriesRunAction(state, action)) {
        return state;
      }
      return {
        ...state,
        generatingVideoKey: null,
        generatingSeriesId: null,
        generationMode: null,
        generationProgress: null,
        generationSnapshot: null,
        seriesGenerationQueue:
          action.mode === "series" && state.seriesGenerationQueue?.seriesId === action.seriesId
            ? {
                ...state.seriesGenerationQueue,
                status: "cancelled",
                currentVideoId: null,
                currentVideoTitle: null,
              }
            : state.seriesGenerationQueue,
        generationTasksByKey: setGenerationTaskForKey(
          state.generationTasksByKey,
          createGenerationTaskRecord({
            taskKey: action.taskKey,
            mode: action.mode,
            seriesId: action.seriesId,
            videoId: action.videoId ?? null,
            runId: action.runId ?? null,
            snapshot: action.snapshot ?? { status: "cancelled", stage: "cancelled", progress: null, detail: "任务已取消", error: null },
            subscriptionActive: false,
          }),
        ),
      };
    case "generation_succeeded":
      {
        const isCurrentVideo =
          state.selectedContextType === "video" &&
          state.selectedSeriesId === action.seriesId &&
          state.selectedVideoId === action.videoId;
        const transcriptOnly = action.processingMode === "transcript";
        const nextState = {
          ...state,
          library: action.library ?? markVideoAsReady(state.library, action.seriesId, action.videoId),
          tools: transcriptOnly || !isCurrentVideo || state.tools == null
            ? state.tools
            : {
              ...state.tools,
              overview: {
                ...state.tools.overview,
                generated: true,
                status: "ready",
              },
              mindmap: {
                ...state.tools.mindmap,
                available: true,
                generated: false,
                status: "available",
              },
              knowledgeCards: {
                ...state.tools.knowledgeCards,
                available: true,
                generated: false,
                status: "available",
              },
            },
          generatingVideoKey: null,
          generatingSeriesId: null,
          generationMode: null,
          generationProgress: null,
          generationSnapshot: null,
          generationTasksByKey: setGenerationTaskForKey(
            state.generationTasksByKey,
            createGenerationTaskRecord({
              taskKey: action.taskKey ?? buildVideoGenerationTaskKey(action.seriesId, action.videoId),
              mode: "video",
              seriesId: action.seriesId,
              videoId: action.videoId,
              snapshot: {
                status: "completed",
                stage: "completed",
                progress: 100,
                detail: transcriptOnly ? "字幕已获取" : "AI 概括已生成",
                error: null,
              },
              subscriptionActive: false,
            }),
          ),
        };
        return isCurrentVideo && !transcriptOnly ? createSummaryLoadedState(action.summary, nextState) : nextState;
      }
    case "series_generation_succeeded":
      if (isStaleSeriesRunAction(state, { ...action, mode: "series" })) {
        return state;
      }
      return {
        ...state,
        library: action.library ?? state.library,
        generatingSeriesId: null,
        generatingVideoKey: null,
        generationMode: null,
        generationProgress: null,
        generationSnapshot: null,
        generationTasksByKey: setGenerationTaskForKey(
          state.generationTasksByKey,
          createGenerationTaskRecord({
            taskKey: action.taskKey ?? buildSeriesGenerationTaskKey(action.seriesId),
            mode: "series",
            jobId: action.jobId ?? state.generationTasksByKey[buildSeriesGenerationTaskKey(action.seriesId)]?.jobId ?? null,
            seriesId: action.seriesId,
            runId: action.runId ?? null,
            snapshot: {
              status: "completed",
              stage: "completed",
              progress: 100,
              detail: "系列任务已完成",
              error: null,
            },
            subscriptionActive: false,
          }),
        ),
      };
    case "video_download_started":
      return {
        ...state,
        downloadingVideoKey: buildVideoKey(action.seriesId, action.videoId),
        videoDownloadProgress: null,
        videoDownloadError: null,
        videoDownloadErrorKey: null,
        library: updateVideoCardInLibrary(
          state.library,
          action.seriesId,
          action.videoId,
          (video) => ({
            ...video,
            status: "downloading",
          }),
        ),
        error: "",
      };
    case "video_download_progress_updated":
      return state.downloadingVideoKey !== buildVideoKey(action.seriesId, action.videoId)
        ? state
        : {
            ...state,
            videoDownloadProgress:
              action.progress == null ? state.videoDownloadProgress : Math.max(0, Math.min(100, action.progress)),
          };
    case "video_download_completed":
      return {
        ...state,
        downloadingVideoKey: null,
        videoDownloadProgress: null,
        videoDownloadError: null,
        videoDownloadErrorKey: null,
        library: action.library,
      };
    case "video_download_failed":
      return {
        ...state,
        downloadingVideoKey: null,
        videoDownloadProgress: null,
        videoDownloadError: action.error ?? null,
        videoDownloadErrorKey: buildVideoKey(action.seriesId, action.videoId),
        library: updateVideoCardInLibrary(
          state.library,
          action.seriesId,
          action.videoId,
          restoreLinkedDownloadStatus,
        ),
      };
    case "video_download_cancel_requested":
      return state.downloadingVideoKey !== buildVideoKey(action.seriesId, action.videoId)
        ? state
        : {
            ...state,
            videoDownloadProgress: null,
          };
    case "video_download_cancelled":
      return {
        ...state,
        downloadingVideoKey: null,
        videoDownloadProgress: null,
        videoDownloadError: null,
        videoDownloadErrorKey: null,
        library: updateVideoCardInLibrary(
          state.library,
          action.seriesId,
          action.videoId,
          restoreLinkedDownloadStatus,
        ),
      };
    case "mindmap_generation_started":
      return {
        ...state,
        generatingMindmapKey: action.videoKey,
        mindmapGenerationProgress: { ...createRunningSnapshot("正在准备生成思维导图"), startedAt: action.startedAt },
        error: "",
      };
    case "mindmap_generation_succeeded":
      return createMindmapLoadedState(action.mindmap, {
        ...state,
        tools: state.tools == null
          ? state.tools
          : {
            ...state.tools,
            mindmap: {
              ...state.tools.mindmap,
              available: true,
              generated: true,
              status: "ready",
            },
          },
        generatingMindmapKey: null,
      });
    case "chat_pending_cleared":
      return {
        ...state,
        chatPending: false,
      };
    case "chat_recovery_started":
      return {
        ...state,
        chatRecoveryLoading: true,
      };
    case "chat_recovery_loaded": {
      const nextMessages =
        action.restored && action.messages.length ? action.messages : getChatMessagesForScope(state.chatThreads, action.chatScopeKey);
      return {
        ...state,
        chatRecoveryLoading: false,
        chatRecoveryByScope: setRecoveredChatScope(state.chatRecoveryByScope, action.chatScopeKey, true),
        chatThreads: action.restored && action.messages.length
          ? setChatMessagesForScope(state.chatThreads, action.chatScopeKey, action.messages)
          : state.chatThreads,
        chatMessages: state.chatScopeKey === action.chatScopeKey ? nextMessages : state.chatMessages,
      };
    }
    case "chat_session_started": {
      const chatSessionIdsByScope = setChatSessionIdForScope(
        state.chatSessionIdsByScope,
        action.chatBaseScopeKey,
        action.sessionId,
      );
      const chatSessionListsByScope = appendChatSessionForScope(
        state.chatSessionListsByScope,
        action.chatBaseScopeKey,
        action.sessionMeta,
      );
      persistChatSessionIdsByScope(chatSessionIdsByScope, chatSessionListsByScope, state.preferenceStorage);
      return {
        ...state,
        chatSessionIdsByScope,
        chatSessionListsByScope,
        chatBaseScopeKey: action.chatBaseScopeKey,
        chatScopeKey: action.sessionId,
        chatMessages: createWelcomeChatMessages(),
        chatThreads: setChatMessagesForScope(state.chatThreads, action.sessionId, createWelcomeChatMessages()),
        chatRecoveryByScope: setRecoveredChatScope(state.chatRecoveryByScope, action.sessionId, true),
        chatPending: false,
        contextUsage: null,
        contextUsageLoading: false,
        error: "",
      };
    }
    case "chat_session_selected": {
      const chatSessionIdsByScope = setChatSessionIdForScope(
        state.chatSessionIdsByScope,
        action.chatBaseScopeKey,
        action.sessionId,
      );
      persistChatSessionIdsByScope(chatSessionIdsByScope, state.chatSessionListsByScope, state.preferenceStorage);
      return {
        ...state,
        chatSessionIdsByScope,
        chatBaseScopeKey: action.chatBaseScopeKey,
        chatScopeKey: action.sessionId,
        chatMessages: getChatMessagesForScope(state.chatThreads, action.sessionId),
        chatPending: false,
        chatRecoveryLoading: false,
        contextUsage: getContextUsageForScope(state.contextUsageByScope, action.sessionId),
        contextUsageLoading: false,
      };
    }
    case "chat_session_removed": {
      const nextSessionListsByScope = removeChatSessionForScope(
        state.chatSessionListsByScope,
        action.chatBaseScopeKey,
        action.sessionId,
      );
      const nextChatThreads = removeScopedValue(state.chatThreads, action.sessionId);
      const nextChatRecoveryByScope = removeScopedValue(state.chatRecoveryByScope, action.sessionId);
      const nextContextUsageByScope = removeScopedValue(state.contextUsageByScope, action.sessionId);
      const resolvedSessions = resolveChatSessionsForScope(
        state.chatSessionIdsByScope,
        nextSessionListsByScope,
        action.chatBaseScopeKey,
      );
      persistChatSessionIdsByScope(resolvedSessions.chatSessionIdsByScope, resolvedSessions.chatSessionListsByScope, state.preferenceStorage);
      return {
        ...state,
        chatPending: false,
        chatSessionIdsByScope: resolvedSessions.chatSessionIdsByScope,
        chatSessionListsByScope: resolvedSessions.chatSessionListsByScope,
        chatScopeKey: resolvedSessions.activeSessionId,
        chatMessages: getChatMessagesForScope(nextChatThreads, resolvedSessions.activeSessionId),
        chatThreads: nextChatThreads,
        chatRecoveryByScope: nextChatRecoveryByScope,
        contextUsageByScope: nextContextUsageByScope,
        contextUsage: getContextUsageForScope(nextContextUsageByScope, resolvedSessions.activeSessionId),
        contextUsageLoading: false,
        chatRecoveryLoading: false,
        error: "",
      };
    }
    case "context_usage_loading_started":
      return {
        ...state,
        contextUsageLoading: state.chatScopeKey != null,
      };
    case "context_usage_loaded":
      return {
        ...state,
        contextUsageLoading: false,
        contextUsage:
          action.currentScopeKey === action.chatScopeKey
            ? action.usage
            : state.contextUsage,
        contextUsageByScope: setContextUsageForScope(state.contextUsageByScope, action.chatScopeKey, action.usage),
      };
    case "knowledge_memory_status_loaded":
      return {
        ...state,
        knowledgeMemorySnapshot: action.snapshot,
      };
    case "series_mindmap_loading_started":
      return { ...state, seriesMindmapLoading: true, error: "" };

    case "series_mindmap_loaded":
      return {
        ...state,
        seriesMindmap: action.mindmap,
        seriesMindmapLoading: false,
        seriesSelectedNodeId: action.mindmap?.children?.[0]?.id ?? action.mindmap?.id ?? null,
      };

    case "series_mindmap_cleared":
      return {
        ...state,
        seriesMindmap: null,
        seriesMindmapLoading: false,
        seriesSelectedNodeId: null,
      };

    case "series_mindmap_generation_started":
      return {
        ...state,
        generatingSeriesMindmap: true,
        mindmapGenerationProgress: { ...createRunningSnapshot("正在准备生成系列思维导图"), startedAt: action.startedAt },
        error: "",
      };

    case "series_mindmap_generation_succeeded":
      return {
        ...state,
        seriesMindmap: action.mindmap,
        generatingSeriesMindmap: false,
        seriesSelectedNodeId: action.mindmap?.children?.[0]?.id ?? action.mindmap?.id ?? null,
      };
    case "mindmap_generation_progress_updated":
      return {
        ...state,
        mindmapGenerationProgress: {
          ...action.snapshot,
          startedAt: action.snapshot.startedAt ?? state.mindmapGenerationProgress?.startedAt,
        },
      };

    case "mindmap_generation_progress_cleared":
      return { ...state, mindmapGenerationProgress: null };
    default:
      return state;
  }
}
