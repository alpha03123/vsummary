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

function renderView({ api, features, confirmGeneration, onOpenVideoOverview, onPlay, series = activeSeries }) {
  const host = { features, confirmGeneration, api: { ...api, resourceUrl: (path) => path, dispose: vi.fn() }, storage: localStorage };
  render(
    <WorkspaceProvider host={host}>
      <WorkspaceSeriesOverviewView activeSeries={series} onPlay={onPlay} onOpenVideoOverview={onOpenVideoOverview} />
    </WorkspaceProvider>
  );
}

describe("WorkspaceSeriesOverviewView", () => {
  it("keeps group context visible while deferring the remaining episode frames", async () => {
    const videos = Array.from({ length: 37 }, (_, i) => ({ id: String(i+1), title: `第${i+1}集`, processed: true }));
    const groups = [[0,13], [13,28], [28,37]].map(([start,end]) => ({
      title: `模块${start}`, summary: `说明${start}`, episodes: videos.slice(start,end).map(v => v.id),
    }));
    const api = { loadSeriesDigest: vi.fn().mockResolvedValue({
      payload: { intro: "总览", groups },
      episodes: videos.map(v => ({ video_id: v.id, text: v.title, images: [{ url: "/" + v.id }] })),
    }) };
    renderView({ api, series: { ...activeSeries, videos: videos.toReversed() }, features: { seriesDigest: true } });
    await screen.findByText("说明13");
    expect(screen.getAllByRole("heading", { level: 3 }).map(el => el.textContent)).toEqual(videos.slice(0,13).map(v => v.title));
    expect(document.querySelectorAll("article img")).toHaveLength(13);
    expand("看这 15 集的图文概括");
    expect(document.querySelectorAll("article img")).toHaveLength(28);
  });

  it("opens a cited video without fetching individual summaries and ignores unavailable sources", async () => {
    const onOpenVideoOverview = vi.fn();
    const api = {
      loadSeriesDigest: vi.fn().mockResolvedValue({
        content: "[来源乙](#video-video-2) [来源丙](#video-video-3) [已删除](#video-removed)",
      }),
      loadVideoSummary: vi.fn(),
    };
    renderView({ api, features: { seriesDigest: true }, onOpenVideoOverview });
    fireEvent.click(await screen.findByRole("button", { name: "来源乙" }));
    expect(onOpenVideoOverview).toHaveBeenCalledWith("video-2");
    expect(screen.queryByRole("button", { name: "来源丙" })).toBeNull();
    expect(screen.queryByRole("button", { name: "已删除" })).toBeNull();
    expect(api.loadVideoSummary).not.toHaveBeenCalled();
  });

  it("keeps title navigation separate from frame and chapter playback", async () => {
    const onPlay = vi.fn(), onOpenVideoOverview = vi.fn();
    const api = { loadSeriesDigest: vi.fn().mockResolvedValue({
      payload: { intro: "跨集", insights: [{ text: "联系", sources: [
        { video_id: "video-1", start_seconds: 60, chapter_title: "起点" },
        { video_id: "video-2", start_seconds: 22 },
      ] }] },
      episodes: [{ video_id: "video-2", text: "重点", images: [{ url: "/frame.jpg", start_seconds: 0, chapter_title: "开头" }] }],
    }) };
    renderView({ api, onPlay, onOpenVideoOverview, features: { seriesDigest: true } });
    fireEvent.click(await screen.findByRole("button", { name: /播放 第二讲/ }));
    expect(onPlay).toHaveBeenCalledWith("video-2", { seconds: 0, chapterTitle: "开头" });
    fireEvent.click(screen.getByTitle("起点"));
    expect(onPlay).toHaveBeenLastCalledWith("video-1", { seconds: 60, chapterTitle: "起点" });
    fireEvent.click(screen.getByRole("button", { name: "第二讲" }));
    expect(onOpenVideoOverview).toHaveBeenCalledWith("video-2");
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
});
