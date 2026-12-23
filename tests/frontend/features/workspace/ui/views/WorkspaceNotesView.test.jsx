import { WorkspaceProvider } from "@workspace/runtime/WorkspaceProvider";
import { WorkspaceReadingPane } from "@workspace/workspace/ui/WorkspaceReadingPane";
import { WorkspaceNotesView } from "@workspace/workspace/ui/views/WorkspaceNotesView";
import { render } from "@src/testing/renderWorkspace";
import { act, fireEvent, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

const note = {
  id: "note-1",
  title: "待删除笔记",
  content: "笔记内容",
  source: "manual",
  createdAt: "2026-09-27T12:00:00Z",
  updatedAt: "2026-09-27T12:00:00Z",
};

describe("WorkspaceNotesView", () => {
  it("keeps in-progress notes scoped to the video across panel changes and clears saved edits", async () => {
    const update = vi.fn().mockResolvedValue(note);
    const view = (videoId) => <WorkspaceNotesView key={videoId} notes={{ notes: [note] }}
      noteImageContext={{ seriesId: "series", videoId }} onUpdateNote={update} playbackTime={12} />;
    const { rerender } = render(view("a"));
    fireEvent.click(screen.getByText("记笔记"));
    fireEvent.click(screen.getByText("插入当前时间"));
    rerender(view("b"));
    fireEvent.click(screen.getByText(note.title));
    fireEvent.click(screen.getByTitle("编辑"));
    fireEvent.change(screen.getByPlaceholderText("笔记内容"), { target: { value: "changed" } });
    rerender(null);
    rerender(view("a"));
    expect(screen.getByPlaceholderText("记录重要细节、结论或待办事项...")).toHaveValue("[[TIME:00:12]] ");
    rerender(view("b"));
    expect(screen.getByPlaceholderText("笔记内容")).toHaveValue("changed");
    await act(() => fireEvent.click(screen.getByText("保存修改")));
    expect(update).toHaveBeenCalledWith(note.id, { title: note.title, content: "changed" });
    rerender(null);
    rerender(view("b"));
    expect(screen.queryByPlaceholderText("笔记内容")).toBeNull();
  });

  it("inserts at the selection, reads the exact playhead and leaves the caret after the marker", () => {
    const save = vi.fn();
    render(<WorkspaceNotesView notes={{ notes: [] }} onCreateNote={save}
      canInsertFrame playbackTime={61} playerRef={{ current: { currentTime: 61.125 } }} />);
    fireEvent.click(screen.getByText("记笔记"));
    fireEvent.change(screen.getByPlaceholderText("输入标题..."), { target: { value: "练习" } });
    const field = screen.getByPlaceholderText("记录重要细节、结论或待办事项...");
    fireEvent.change(field, { target: { value: "前替换后" } });
    field.setSelectionRange(1, 3);
    fireEvent.click(screen.getByText("插入当前时间"));
    expect(field.value).toBe("前[[TIME:01:01.125]] 后");
    expect(field.selectionStart).toBe(field.value.length - 1);
    fireEvent.click(screen.getByText("插入当前画面"));
    expect(field.value).toBe("前[[TIME:01:01.125]] \n\n[[IMG:01:01.125]]\n\n后");
    fireEvent.click(screen.getByText("保存笔记"));
    expect(save).toHaveBeenCalledWith({ title: "练习", content: field.value, source: "manual" });
  });

  it("seeks from both markers and edits a note at time zero without chapters", () => {
    const seek = vi.fn();
    const update = vi.fn();
    const content = "[[TIME:01:20.25]]\n\n[[IMG:80.25]]";
    render(<WorkspaceNotesView notes={{ notes: [{ ...note, content }] }} playbackTime={0} canInsertFrame
      noteImageContext={{ seriesId: "s", videoId: "v", durationSeconds: Infinity }} onSeek={seek} onUpdateNote={update} />);
    fireEvent.click(screen.getByText(note.title));
    fireEvent.click(screen.getByRole("button", { name: "01:20" }));
    const image = screen.getByRole("img");
    expect(image.getAttribute("src")).toBe("/api/videos/s/v/frames/80.25.jpg");
    fireEvent.click(image);
    expect(seek.mock.calls).toEqual([[{ seconds: 80.25 }], [{ seconds: 80.25 }]]);
    fireEvent.click(screen.getByTitle("编辑"));
    const field = screen.getByPlaceholderText("笔记内容");
    field.setSelectionRange(0, 0);
    fireEvent.click(screen.getByText("插入当前时间"));
    fireEvent.click(screen.getByText("保存修改"));
    expect(update).toHaveBeenCalledWith(note.id, { title: note.title, content: "[[TIME:00:00]] " + content });
  });

  it("blocks stale insertion without a player and hides unsupported capture", () => {
    render(<WorkspaceNotesView notes={{ notes: [] }} />);
    fireEvent.click(screen.getByText("记笔记"));
    expect(screen.getByText("插入当前时间")).toBeDisabled();
    expect(screen.queryByText("插入当前画面")).toBeNull();
  });

  it("keeps the draft on save failure and closes only after a successful retry", async () => {
    const save = vi.fn().mockResolvedValueOnce(undefined).mockResolvedValueOnce(note);
    render(<WorkspaceNotesView notes={{ notes: [] }} onCreateNote={save} />);
    fireEvent.click(screen.getByText("记笔记"));
    fireEvent.change(screen.getByPlaceholderText("输入标题..."), { target: { value: "练习" } });
    const field = screen.getByPlaceholderText("记录重要细节、结论或待办事项...");
    fireEvent.change(field, { target: { value: "保留正文" } });
    await act(() => fireEvent.click(screen.getByText("保存笔记")));
    expect(field).toHaveValue("保留正文");
    await act(() => fireEvent.click(screen.getByText("保存笔记")));
    expect(field).not.toBeInTheDocument();
  });

  it("opens the correct episode and playback position from both kinds of global note links", async () => {
    const onSelectVideo = vi.fn();
    const host = {
      storage: localStorage,
      api: {
        resourceUrl: (url) => url,
        dispose: vi.fn(),
        loadSeriesNotes: async () => [{ videoId: "second", notes: [{
          ...note, content: "[[TIME:00:14]]\n\n[[IMG:66.75]]",
        }] }],
      },
    };
    render(
      <WorkspaceProvider host={host}>
        <WorkspaceReadingPane toolId="series-notes" selectedContextType="series" onSelectVideo={onSelectVideo}
          activeSeries={{ id: "course", videos: [{ id: "first", title: "甲" }, { id: "second", title: "乙" }] }} />
      </WorkspaceProvider>,
    );
    fireEvent.click(await screen.findByRole("button", { name: "00:14" }));
    fireEvent.click(screen.getByRole("img"));
    expect(onSelectVideo.mock.calls).toEqual([
      ["course", "second", { seconds: 14 }],
      ["course", "second", { seconds: 66.75 }],
    ]);
  });

  it("requires confirmation before deleting a manual note", () => {
    const onDeleteNote = vi.fn();
    render(
      <WorkspaceNotesView
        notes={{ notes: [note] }}
        notesLoading={false}
        savingNote={false}
        onCreateNote={vi.fn()}
        onUpdateNote={vi.fn()}
        onDeleteNote={onDeleteNote}
      />,
    );

    fireEvent.click(screen.getByText("待删除笔记"));
    fireEvent.click(screen.getByRole("button", { name: "删除笔记" }));

    expect(screen.getByText("删除这条笔记？")).toBeInTheDocument();
    expect(onDeleteNote).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "确认删除" }));

    expect(onDeleteNote).toHaveBeenCalledWith("note-1");
  });
});
