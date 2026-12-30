import { act, render, renderHook } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { WorkspaceProvider } from "@workspace/runtime/WorkspaceProvider";
import { useWorkspaceController } from "@workspace/workspace/model/useWorkspaceController";
import { WorkspaceLibraryHomePane } from "@workspace/workspace/ui/WorkspaceLibraryHomePane";

afterEach(() => vi.useRealTimers());

function workspace() {
  const videos = ["A", "B"].map((id) => ({ id, title: id, processed: true }));
  const library = { series: [{ id: "s", title: "Series", videos }] };
  const api = {
    dispose: vi.fn(),
    checkBackendHealth: async () => true,
    loadWorkspaceLibrary: vi.fn(async () => library),
    loadAgentMemoryStatus: async () => ({ status: "idle" }),
    loadAgentSessionRecovery: async () => ({ restored: false, messages: [] }),
    loadAgentContextUsage: async () => null,
    loadVideoGenerationStatus: vi.fn(async () => ({ snapshot: { status: "idle" } })),
    loadVideoNotes: async () => null,
    loadVideoTools: async (seriesId, videoId) => ({
      seriesId, videoId, overview: { generated: true }, aiSummary: { generated: true },
      knowledgeCards: { generated: false }, mindmap: { generated: false },
    }),
    loadVideoSummary: vi.fn(async (seriesId, videoId) => ({ seriesId, videoId, chapters: [] })),
    loadVideoAiSummary: async (_, videoId) => ({ title: videoId, content: videoId }),
    subscribeDurableJobProgress: vi.fn(() => vi.fn()),
  };
  const host = { api, storage: window.localStorage, features: { mediaPreview: false } };
  function wrapper({ children }) {
    return <WorkspaceProvider host={host}>{children}</WorkspaceProvider>;
  }
  async function openVideo() {
    const { result } = renderHook(useWorkspaceController, { wrapper });
    await act(async () => result.current.onSelectVideo("s", "A"));
    return result;
  }
  async function finish() {
    const [, listener] = api.subscribeDurableJobProgress.mock.calls[0];
    await act(async () => listener({ status: "completed", progress: 100 }));
  }
  return { api, wrapper, openVideo, finish };
}

it("keeps B's editable content and tools when A's AI job finishes after navigation", async () => {
  const { api, openVideo, finish } = workspace();
  api.generateVideoAiSummary = async () => ({ jobId: "summary" });
  api.updateVideoAiSummary = vi.fn(async (_, __, summary) => summary);
  const result = await openVideo();
  await act(async () => result.current.onGenerateAiSummary());
  await act(async () => result.current.onSelectVideo("s", "B"));
  expect(result.current.aiSummary.content).toBe("B");
  await finish();
  expect(result.current.aiSummary.content).toBe("B");
  expect(result.current.tools.videoId).toBe("B");
  await act(async () => result.current.onUpdateAiSummary({ ...result.current.aiSummary, title: "edited" }));
  expect(api.updateVideoAiSummary).toHaveBeenCalledWith("s", "B", { title: "edited", content: "B" });
});

it.each([
  ["KnowledgeCards", "knowledgeCardsGenerating", "knowledgeCardsLoading"],
  ["Mindmap", "isGeneratingMindmapSelectedVideo", "mindmapGenerationProgress"],
])("releases %s generation when fetching the completed result fails", async (tool, generating, pending) => {
  const { api, openVideo, finish } = workspace();
  api[`generateVideo${tool}`] = async () => ({ jobId: "job" });
  api[`loadVideo${tool}`] = vi.fn().mockRejectedValue(new Error("503"));
  const result = await openVideo();
  await act(async () => result.current[`onGenerate${tool}`]());
  expect(result.current[generating]).toBe(true);
  await finish();
  expect(api[`loadVideo${tool}`]).toHaveBeenCalledWith("s", "A");
  expect(result.current[generating]).toBe(false);
  expect(result.current[pending]).toBeFalsy();
  expect(result.current.state.error).toBeTruthy();
});

it("clears series mindmap progress when its final read fails", async () => {
  const { api, openVideo, finish } = workspace();
  api.loadSeriesGenerationStatus = async () => ({ snapshot: { status: "idle" } });
  api.generateSeriesMindmap = async () => ({ jobId: "map" });
  api.loadSeriesMindmap = vi.fn().mockResolvedValueOnce(null).mockRejectedValue(new Error("503"));
  const result = await openVideo();
  await act(async () => result.current.onSelectSeries("s"));
  await act(async () => result.current.onGenerateSeriesMindmap());
  expect(result.current.generatingSeriesMindmap).toBe(true);
  await finish();
  expect(result.current.generatingSeriesMindmap).toBe(false);
  expect(result.current.mindmapGenerationProgress).toBeNull();
  expect(result.current.state.error).toBeTruthy();
});

it("refreshes the overview on video completion even if the library object stays unchanged", async () => {
  const { api, openVideo, finish } = workspace();
  api.loadVideoGenerationStatus.mockResolvedValue({ jobId: "video", snapshot: { status: "running" } });
  const result = await openVideo();
  expect(result.current.summary.videoId).toBe("A");
  const refreshed = { seriesId: "s", videoId: "A", chapters: [{ id: "new" }] };
  api.loadVideoSummary.mockResolvedValue(refreshed);
  await finish();
  expect(result.current.summary).toEqual(refreshed);
});

it("reloads the library when an active job leaves the home page poll", async () => {
  vi.useFakeTimers();
  const { api, wrapper } = workspace();
  api.loadJobs = vi.fn()
    .mockResolvedValueOnce({ items: [{ job_id: "job", resource: { type: "video", id: "A" }, status: "running" }] })
    .mockResolvedValue({ items: [] });
  let library;
  function Home() {
    const controller = useWorkspaceController();
    library = controller.state.library;
    return <WorkspaceLibraryHomePane library={library} onRefreshLibrary={controller.onRefreshLibrary} />;
  }
  await act(async () => { render(<Home />, { wrapper }); });
  expect(api.loadJobs).toHaveBeenCalledOnce();
  const updated = { series: [{ ...library.series[0], title: "updated" }] };
  api.loadWorkspaceLibrary.mockResolvedValue(updated);
  await act(async () => vi.advanceTimersByTimeAsync(5000));
  expect(api.loadJobs).toHaveBeenCalledTimes(2);
  expect(api.loadWorkspaceLibrary).toHaveBeenCalledTimes(2);
  expect(library).toEqual(updated);
});

it("receives a pending card job when returning to its video and isolates a note conflict", async () => {
  const { api, openVideo, finish } = workspace();
  api.generateVideoKnowledgeCards = async () => ({ jobId: "cards-a" });
  api.loadVideoKnowledgeCards = async () => ({ cards: [{ id: "new" }] });
  api.updateVideoNote = vi.fn().mockRejectedValue(new Error("conflict"));
  const result = await openVideo();
  await act(async () => result.current.onGenerateKnowledgeCards());
  await act(async () => result.current.onUpdateNote("n", { rowVersion: 1, title: "t", content: "c" }));
  expect(result.current.knowledgeCardsGenerating).toBe(true);
  expect(result.current.state.error).toBe("conflict");
  await act(async () => result.current.onSelectVideo("s", "B"));
  await act(async () => result.current.onSelectVideo("s", "A"));
  await finish();
  expect(result.current.state.knowledgeCards.cards[0].id).toBe("new");
});
