import { WorkspaceSeriesOverviewView } from "@workspace/workspace/ui/views/WorkspaceSeriesOverviewView";
import { WorkspaceProvider } from "@workspace/runtime/WorkspaceProvider";
import { act, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const intersections = new Map();

beforeEach(() => {
  vi.stubGlobal("IntersectionObserver", class {
    constructor(callback) {
      this.callback = callback;
      intersections.set(this, new Set());
    }
    observe(target) {
      intersections.get(this).add(target);
    }
    unobserve(target) {
      intersections.get(this).delete(target);
    }
    disconnect() {
      intersections.delete(this);
    }
  });
});

afterEach(() => {
  intersections.clear();
  vi.unstubAllGlobals();
});

function approachNextVideo() {
  return act(async () => {
    for (const [observer, targets] of intersections) {
      for (const target of targets) {
        observer.callback([{ target, isIntersecting: true, boundingClientRect: target.getBoundingClientRect() }]);
      }
    }
  });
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
    core_problem: "核心问题",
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

function renderView({ loadVideoSummary, citationFocus }) {
  const host = { api: { loadVideoSummary, resourceUrl: (path) => path, dispose: vi.fn() }, storage: localStorage };
  const view = (series) => (
    <WorkspaceProvider host={host}>
      <WorkspaceSeriesOverviewView activeSeries={series} ui={{ showTakeaways: true }} citationFocus={citationFocus} />
    </WorkspaceProvider>
  );
  const { rerender, unmount } = render(view(activeSeries));
  return { loadVideoSummary, refresh: (series) => rerender(view(series)), unmount };
}

describe("WorkspaceSeriesOverviewView", () => {
  it("loads on approach, reuses unchanged summaries and refreshes only the revised video", async () => {
    const loadVideoSummary = vi.fn(async (_, id) => createSummary(id));
    const { refresh } = renderView({ loadVideoSummary });
    await screen.findByText("video-1");
    expect(loadVideoSummary).toHaveBeenCalledTimes(1);
    await approachNextVideo();
    await screen.findByText("video-2");
    expect(loadVideoSummary).toHaveBeenCalledTimes(2);

    refresh(structuredClone(activeSeries));
    expect(loadVideoSummary).toHaveBeenCalledTimes(2);
    const changed = structuredClone(activeSeries);
    changed.videos[1].updatedAt = "2026-12-17T12:00:00";
    refresh(changed);
    await approachNextVideo();
    await screen.findByText("video-2");
    expect(loadVideoSummary.mock.calls.map(([, id]) => id)).toEqual(["video-1", "video-2", "video-2"]);
  });

  it("aborts stale requests when the reader switches videos or leaves the panel", async () => {
    const loadVideoSummary = vi.fn(() => new Promise(() => {}));
    const { unmount } = renderView({ loadVideoSummary });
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
    await screen.findByText("第一讲概况");
    await approachNextVideo();
    fireEvent.click(await screen.findByRole("button", { name: "重新读取概括" }));
    await approachNextVideo();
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

    await screen.findByText("第一讲概况");
    await approachNextVideo();
    await screen.findByText("第二讲概况");
    expect(document.getElementById("overview-transcript-video-1-chapter-1")).toBeInTheDocument();
    expect(document.getElementById("overview-transcript-video-2-chapter-1")).toBeInTheDocument();
  });
});
