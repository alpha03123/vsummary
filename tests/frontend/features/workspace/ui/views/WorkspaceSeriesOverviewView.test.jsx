import { WorkspaceSeriesOverviewView } from "@workspace/workspace/ui/views/WorkspaceSeriesOverviewView";
import { WorkspaceProvider } from "@workspace/runtime/WorkspaceProvider";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

function expand(title) {
  fireEvent.click(screen.getByRole("button", { name: title }));
}

const activeSeries = {
  id: "series-1",
  title: "测试系列",
  videos: [
    { id: "video-1", title: "第一讲", processed: true },
    { id: "video-2", title: "第二讲", processed: true },
    { id: "video-3", title: "第三讲", processed: false },
  ],
};

function createSummary(title) {
  return {
    title,
    core_problem: title,
    key_takeaways: ["关键结论"],
    chapters: [
      {
        id: `${title}-chapter-1`,
        title: "章节一",
        start_seconds: 0,
        end_seconds: 10,
        summary: "章节说明",
        key_points: ["章节要点"],
        transcript_segments: [],
      },
    ],
  };
}

function renderView({ loadVideoSummary, citationFocus, api, features, confirmGeneration }) {
  const host = { features, confirmGeneration, api: { ...api, loadVideoSummary, resourceUrl: (path) => path, dispose: vi.fn() }, storage: localStorage };
  const view = (series) => (
    <WorkspaceProvider host={host}>
      <WorkspaceSeriesOverviewView activeSeries={series} ui={{ showTakeaways: true }} citationFocus={citationFocus} />
    </WorkspaceProvider>
  );
  const { rerender, unmount } = render(view(activeSeries));
  return { loadVideoSummary, refresh: (series) => rerender(view(series)), unmount };
}

describe("WorkspaceSeriesOverviewView", () => {
  it("orders both the episode list and scope picker by episode number without loading details", () => {
    const { refresh, loadVideoSummary } = renderView({ loadVideoSummary: vi.fn() });
    const videos = [100, 9, 22].map((number) => ({
      id: String(number), title: `第${number}集`, processed: true,
    }));
    refresh({ ...activeSeries, videos });
    const expected = ["第9集", "第22集", "第100集"];
    expect(screen.getAllByRole("heading", { level: 3 }).map((row) => row.textContent)).toEqual(expected);
    expand("选择视频概括");
    expect(screen.getAllByRole("option").slice(1).map((option) => option.textContent)).toEqual(expected);
    expect(videos.map((video) => video.id)).toEqual(["100", "9", "22"]);
    expect(loadVideoSummary).not.toHaveBeenCalled();
  });

  it("does not call digest endpoints for a host without the feature", () => {
    const api = { loadSeriesDigest: vi.fn() };
    renderView({ api });
    expect(api.loadSeriesDigest).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "生成全局概括" })).toBeNull();
  });

  it("waits for host approval and can submit after dismissing the first quote", async () => {
    const confirmGeneration = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    const api = {
      loadSeriesDigest: vi.fn().mockResolvedValue({}),
      generateSeriesDigest: vi.fn().mockResolvedValue({ job_id: "job" }),
      subscribeDurableJobProgress: vi.fn(),
    };
    renderView({ api, confirmGeneration, features: { seriesDigest: true, generationCancellation: false } });
    const submit = await screen.findByRole("button", { name: "生成全局概括" });
    await act(async () => fireEvent.click(submit));
    expect(confirmGeneration).toHaveBeenCalledWith({
      resource_type: "series", resource_id: activeSeries.id, operation: "generate_series_digest",
    });
    expect(api.generateSeriesDigest).not.toHaveBeenCalled();
    expect(submit).toBeEnabled();
    expect(screen.queryByRole("alert")).toBeNull();
    await act(async () => fireEvent.click(submit));
    expect(api.generateSeriesDigest).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("button", { name: "取消生成" })).toBeNull();
  });

  it("keeps previous Markdown through failure, cancels and reloads after success", async () => {
    let emit;
    const api = {
      loadSeriesDigest: vi.fn().mockResolvedValueOnce({ content: "**旧版**", stale: true })
        .mockResolvedValue({ content: "新版" }),
      generateSeriesDigest: vi.fn().mockResolvedValue({ job_id: "job" }),
      subscribeDurableJobProgress: vi.fn((_, listener) => { emit = listener; return vi.fn(); }),
      cancelDurableJob: vi.fn(),
    };
    renderView({ api, features: { seriesDigest: true } });
    await screen.findByText("旧版");
    expect(api.generateSeriesDigest).not.toHaveBeenCalled();
    expand("重新生成");
    await screen.findByRole("button", { name: "取消生成" });
    await act(() => emit({ status: "failed", error: "超时" }));
    expect(screen.getByRole("alert")).toHaveTextContent("超时");
    expect(screen.getByText("旧版")).toBeInTheDocument();
    expand("重新生成");
    fireEvent.click(await screen.findByRole("button", { name: "取消生成" }));
    expect(api.cancelDurableJob).toHaveBeenCalledWith("job");
    await act(() => emit({ status: "cancelled" }));
    expand("重新生成");
    await screen.findByRole("button", { name: "取消生成" });
    await act(() => emit({ status: "completed" }));
    await screen.findByText("新版");
    expect(screen.queryByText("旧版")).toBeNull();
  });

  it("loads only expanded episodes, reuses unchanged summaries and refreshes only the revised video", async () => {
    const loadVideoSummary = vi.fn(async (_, id) => createSummary(id));
    const { refresh } = renderView({ loadVideoSummary });
    expect(loadVideoSummary).not.toHaveBeenCalled();
    expand("第一讲");
    await screen.findByText("video-1");
    expect(screen.getByRole("button", { name: "第一讲" })).toHaveAttribute("aria-expanded", "true");
    expect(loadVideoSummary).toHaveBeenCalledTimes(1);
    expand("第二讲");
    await screen.findByText("video-2");
    expect(loadVideoSummary).toHaveBeenCalledTimes(2);

    refresh(structuredClone(activeSeries));
    expect(loadVideoSummary).toHaveBeenCalledTimes(2);
    const changed = structuredClone(activeSeries);
    changed.videos[1].updatedAt = "2026-12-17T12:00:00";
    refresh(changed);

    await screen.findByText("video-2");
    expect(loadVideoSummary.mock.calls.map(([, id]) => id)).toEqual(["video-1", "video-2", "video-2"]);
  });

  it("aborts stale requests when the reader switches videos or leaves the panel", async () => {
    const loadVideoSummary = vi.fn(() => new Promise(() => {}));
    const { unmount } = renderView({ loadVideoSummary });
    expand("第一讲");
    const firstSignal = loadVideoSummary.mock.calls[0][2];
    fireEvent.click(screen.getByRole("button", { name: "选择视频概括" }));
    fireEvent.click(screen.getByRole("option", { name: "第二讲" }));
    expect(firstSignal.aborted).toBe(true);
    const [, id, secondSignal] = loadVideoSummary.mock.lastCall;
    expect(id).toBe("video-2");
    expect(secondSignal.aborted).toBe(false);
    unmount();
    expect(secondSignal.aborted).toBe(true);
  });

  it("allows retrying an individual failure without reloading earlier videos", async () => {
    const loadVideoSummary = vi.fn()
      .mockResolvedValueOnce(createSummary("第一讲概况"))
      .mockRejectedValueOnce(new Error("读取失败"))
      .mockResolvedValueOnce(createSummary("第二讲概况"));
    renderView({ loadVideoSummary });
    expand("第一讲");
    await screen.findByText("第一讲概况");
    expand("第二讲");
    fireEvent.click(await screen.findByRole("button", { name: "重新读取概括" }));

    await screen.findByText("第二讲概况");
    expect(loadVideoSummary.mock.calls.map(([, id]) => id)).toEqual(["video-1", "video-2", "video-2"]);
  });

  it("expands and highlights the cited transcript segment in the matching video overview", async () => {
    const citedSummary = createSummary("第二讲概况");
    citedSummary.chapters[0].transcript_segments = [{
      start_seconds: 2,
      end_seconds: 4,
      text: "被引用的转写片段",
    }];

    const { loadVideoSummary } = renderView({
      loadVideoSummary: vi.fn().mockResolvedValue(citedSummary),
      citationFocus: {
        videoId: "video-2",
        seconds: 3,
        endSeconds: 3,
        requestId: "citation-1",
      },
    });

    await screen.findByRole("button", { name: /被引用的转写片段/ });

    expect(loadVideoSummary).toHaveBeenCalledTimes(1);
    expect(screen.queryByText("第一讲概况")).not.toBeInTheDocument();
    expect(screen.getByText("第二讲概况")).toBeInTheDocument();
    expect(document.getElementById("overview-transcript-video-2-第二讲概况-chapter-1")).toHaveProperty("open", true);
  });

  it("uses video-scoped transcript ids when multiple overviews share a chapter id", async () => {
    const firstSummary = createSummary("第一讲概况");
    const secondSummary = createSummary("第二讲概况");
    firstSummary.chapters[0].id = "chapter-1";
    secondSummary.chapters[0].id = "chapter-1";
    firstSummary.chapters[0].transcript_segments = [{ start_seconds: 0, end_seconds: 1, text: "第一讲转写" }];
    secondSummary.chapters[0].transcript_segments = [{ start_seconds: 0, end_seconds: 1, text: "第二讲转写" }];

    renderView({
      loadVideoSummary: vi.fn().mockResolvedValueOnce(firstSummary).mockResolvedValueOnce(secondSummary),
    });

    expand("第一讲");
    await screen.findByText("第一讲概况");
    expand("第二讲");
    await screen.findByText("第二讲概况");
    expect(document.getElementById("overview-transcript-video-1-chapter-1")).toBeInTheDocument();
    expect(document.getElementById("overview-transcript-video-2-chapter-1")).toBeInTheDocument();
  });
});
