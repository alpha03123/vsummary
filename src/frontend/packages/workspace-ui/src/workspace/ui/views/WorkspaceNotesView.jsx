import { useRef, useState } from "react";
import { LoaderCircle, PencilLine, Trash2, Plus, Calendar, Clock, Camera } from "lucide-react";

import { useNoteDraft } from "../../../runtime/WorkspaceProvider";
import { buildVideoKey } from "../../model/workspaceControllerUtils";
import { formatTimestamp } from "../../../shared/lib/time";
import { WorkspaceStateBlock } from "../shared/WorkspaceStateBlock";
import { WorkspaceBackButton } from "../shared/WorkspaceBackButton";
import { WorkspaceConfirmDialog } from "../shared/WorkspaceConfirmDialog";
import { WorkspaceMarkdownMessage } from "../shared/WorkspaceMarkdownMessage";

// 笔记时间戳由后端以 UTC 存储（形如 2026-09-17T11:30:16.056886Z），
// 这里统一转换为浏览器本地时区后再展示，避免直接截断字符串导致显示成 UTC 时间。
export function formatNoteTimestamp(value) {
  if (!value) {
    return "";
  }
  const normalized = String(value).replace(/(\.\d{3})\d+/, "$1");
  const date = new Date(normalized);
  if (Number.isNaN(date.getTime())) {
    return String(value).replace("T", " ").replace("Z", "").substring(0, 16);
  }
  const pad = (number) => String(number).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

function NoteEditor({ savingNote, value, onChange, playbackTime, playerRef, canInsertFrame, insertionHint, placeholder }) {
  const editor = useRef(null);
  const ready = Number.isFinite(playbackTime);
  const [feedback, setFeedback] = useState("");

  function insert(kind) {
    const field = editor.current;
    const time = playerRef?.current?.currentTime ?? playbackTime;
    const seconds = Math.round(time * 1000) / 1000;
    const fraction = String(seconds).split(".")[1];
    const label = formatTimestamp(seconds) + (fraction ? "." + fraction : "");
    const marker = `[[${kind}:${label}]]`;
    const text = kind === "IMG" ? `\n\n${marker}\n\n` : marker + " ";
    field.setRangeText(text, field.selectionStart, field.selectionEnd, "end");
    onChange(field.value);
    field.focus();
    setFeedback(kind === "IMG" ? `已插入 ${label} 的画面，保存时截取。` : `已插入时间 ${label}，保存后可点击跳转。`);
  }

  const button = "inline-flex items-center gap-1.5 rounded-lg bg-soft px-2.5 py-2 text-xs font-medium text-body enabled:hover:text-accent disabled:cursor-not-allowed disabled:opacity-50";
  return (
    <fieldset disabled={savingNote} className="min-w-0 space-y-3">
      <div className="flex flex-wrap items-center gap-2">
        <button type="button" className={button} disabled={!ready} onClick={() => insert("TIME")}>
          <Clock size={14} />插入当前时间
        </button>
        {canInsertFrame && <button type="button" className={button} disabled={!ready} onClick={() => insert("IMG")}>
          <Camera size={14} />插入当前画面
        </button>}
        {ready && <span className="text-xs tabular-nums text-subtle">{formatTimestamp(playbackTime)}</span>}
      </div>
      <p role="status" className="text-xs leading-5 text-subtle">
        {!ready ? insertionHint ?? "打开视频预览并等待播放器就绪后即可插入。" : feedback || (insertionHint && !playerRef?.current ? "使用上次预览的位置，打开视频预览可调整时间。" : "内容会插入光标所在位置。")}
      </p>
      <textarea ref={editor} value={value} placeholder={placeholder}
        onChange={(event) => { setFeedback(""); onChange(event.target.value); }}
        className="min-h-[240px] w-full rounded-xl border border-line bg-muted px-4 py-3 text-sm leading-7 text-strong outline-none focus:border-accent focus:bg-surface" />
    </fieldset>
  );
}

function FrameWarning({ note }) {
  return note.frameWarning ? <p role="alert" className="mt-3 text-sm text-warning">{note.frameWarning}</p> : null;
}

function NoteListItem({ note, onOpen }) {
  const pending = note.pending === true;
  return (
    <article
      onClick={pending ? undefined : () => onOpen(note)}
      className={`group rounded-2xl border border-line/60 bg-surface p-5 transition-all ${
        pending
          ? "cursor-default"
          : "cursor-pointer hover:border-accent/40 hover:shadow-md hover:shadow-accent/5 dark:hover:border-accent/40"
      }`}
    >
      <div className="flex items-center justify-between gap-4">
        <h3 className="font-bold text-strong line-clamp-1">{note.title}</h3>
        <span className={`shrink-0 rounded-full px-2 py-0.5 text-xs font-bold uppercase tracking-wider ${note.source === "agent" ? "bg-info-subtle text-info" : "bg-soft text-subtle"}`}>
          {note.source === "agent" ? "AGENT" : "Manual"}
        </span>
      </div>
      <p className="mt-2 line-clamp-2 text-sm leading-relaxed text-subtle">
        {note.content.replace(/\[\[(TIME|IMG):([\d:.]+)\]\]/g, (_, kind, time) => kind === "IMG" ? `〔画面 ${time}〕` : time)}
      </p>
      <FrameWarning note={note} />
      <div className="mt-4 flex items-center text-xs font-medium text-faint">
        {pending ? (
          <>
            <LoaderCircle size={12} className="mr-1.5 animate-spin" />
            正在生成
          </>
        ) : (
          <>
            <Calendar size={12} className="mr-1.5" />
            {formatNoteTimestamp(note.createdAt)}
          </>
        )}
      </div>
    </article>
  );
}

export function WorkspaceNotesView({
  notes,
  notesLoading,
  savingNote,
  onCreateNote,
  onUpdateNote,
  onDeleteNote,
  playbackTime,
  playerRef,
  canInsertFrame,
  insertionHint,
  noteImageContext = null,
  onSeek,
}) {
  const videoKey = buildVideoKey(noteImageContext?.seriesId, noteImageContext?.videoId);
  const creating = useNoteDraft(videoKey);
  const editing = useNoteDraft(`edit:${videoKey}`);
  const [viewState, setViewState] = useState(() => editing[0] ? "detail" : creating[0] ? "create" : "list");
  const [selectedNoteId, setSelectedNoteId] = useState(editing[0]?.id ?? null);
  const [draft, setDraft] = viewState === "detail" ? editing : creating;
  const [pendingDeleteNoteId, setPendingDeleteNoteId] = useState(null);
  const selectedNote = notes?.notes?.find((n) => n.id === selectedNoteId);
  const isEditing = Boolean(selectedNoteId && draft?.id === selectedNoteId);
  const title = draft?.title ?? "";
  const content = draft?.content ?? "";
  const canSave = !savingNote && title.trim() && content.trim();

  function changeTitle(event) {
    setDraft({ ...draft, title: event.target.value });
  }

  function changeContent(value) {
    setDraft({ ...draft, content: value });
  }

  async function saveNote() {
    if (!canSave) return;
    const saved = isEditing
      ? await onUpdateNote(selectedNoteId, { title, content, rowVersion: draft.rowVersion })
      : await onCreateNote({ title, content, source: "manual" });
    if (!saved) return;
    setDraft(null);
    if (!isEditing) setViewState("list");
  }

  function openDetail(note) {
    setSelectedNoteId(note.id);
    setViewState("detail");
  }

  function handleStartEdit() {
    setDraft({ id: selectedNote.id, rowVersion: selectedNote.rowVersion, title: selectedNote.title, content: selectedNote.content });
  }

  function handleCancelEdit() {
    setDraft(null);
  }

  function handleDeleteNote(id) {
    setPendingDeleteNoteId(id);
  }

  function confirmDeleteNote() {
    if (!pendingDeleteNoteId || savingNote) {
      return;
    }
    const deletedNoteId = pendingDeleteNoteId;
    setPendingDeleteNoteId(null);
    onDeleteNote(deletedNoteId);
    if (viewState === "detail" && selectedNoteId === deletedNoteId) {
      setViewState("list");
      setSelectedNoteId(null);
    }
  }

  if (notesLoading) {
    return (
      <WorkspaceStateBlock
        title="载入笔记"
        description="正在读取当前视频的笔记。"
        loading
      />
    );
  }

  // ========== 新建视图 ==========
  if (viewState === "create") {
    return (
      <div className="flex h-full flex-col gap-4 animate-in fade-in slide-in-from-right-4 duration-300">
        <div className="flex items-center justify-between px-2">
          <WorkspaceBackButton
            onClick={() => setViewState("list")}
            label="返回列表"
            variant="chevron"
            className="text-sm"
          />
          <h2 className="text-sm font-bold tracking-widest text-faint uppercase">新建笔记</h2>
          <div className="w-[88px]" /> {/* 占位符以居中标题 */}
        </div>
        
        <section className="rounded-3xl border border-line/80 bg-surface p-4 @[480px]:p-6 shadow-sm">
          <input
            disabled={savingNote}
            value={title}
            onChange={changeTitle}
            placeholder="输入标题..."
            className="w-full bg-transparent text-xl font-bold text-strong placeholder:text-ghost outline-none transition focus:placeholder:text-ghost"
          />
          <div className="my-4 h-px w-full bg-soft" />
          <NoteEditor savingNote={savingNote} value={content} onChange={changeContent} placeholder="记录重要细节、结论或待办事项..."
            playbackTime={playbackTime} playerRef={playerRef} canInsertFrame={canInsertFrame} insertionHint={insertionHint} />
          <div className="mt-6 flex justify-end">
            <button
              type="button"
              onClick={saveNote}
              disabled={!canSave}
              className="inline-flex items-center justify-center gap-2 rounded-full bg-inverse px-6 py-2.5 text-sm font-semibold text-on-accent transition hover:bg-accent hover:shadow-md hover:shadow-accent/20 disabled:cursor-not-allowed disabled:opacity-40 dark:hover:bg-accent dark:hover:text-strong"
            >
              {savingNote ? <LoaderCircle size={16} className="animate-spin" /> : <PencilLine size={16} />}
              保存笔记
            </button>
          </div>
        </section>
      </div>
    );
  }

  // ========== 详情/编辑视图 ==========
  if (viewState === "detail" && selectedNote) {
    return (
      <div className="flex h-full flex-col gap-4 animate-in fade-in slide-in-from-right-4 duration-300">
        <div className="flex items-center justify-between px-2">
          <WorkspaceBackButton
            onClick={() => { setViewState("list"); handleCancelEdit(); }}
            label="返回列表"
            variant="chevron"
            className="text-sm"
          />
          <div className="flex items-center gap-2">
            {isEditing ? (
              <>
                <button
                  onClick={handleCancelEdit}
                  className="rounded-full border border-line px-4 py-1.5 text-xs font-bold text-subtle transition hover:bg-muted"
                >
                  取消
                </button>
                <button
                  onClick={saveNote}
                  disabled={!canSave}
                  className="rounded-full bg-inverse px-4 py-1.5 text-xs font-bold text-on-accent transition hover:bg-accent disabled:cursor-not-allowed disabled:opacity-50"
                >
                  保存修改
                </button>
              </>
            ) : (
              <>
                <button
                  onClick={handleStartEdit}
                  className="flex h-8 w-8 items-center justify-center rounded-full text-subtle hover:bg-soft hover:text-strong"
                  title="编辑"
                >
                  <PencilLine size={15} />
                </button>
                <button
                  onClick={() => handleDeleteNote(selectedNote.id)}
                  disabled={savingNote}
                  aria-label="删除笔记"
                  className="flex h-8 w-8 items-center justify-center rounded-full text-subtle hover:bg-danger-subtle hover:text-danger"
                  title="删除"
                >
                  <Trash2 size={15} />
                </button>
              </>
            )}
          </div>
        </div>

        <article className="rounded-3xl border border-line/80 bg-surface p-4 @[480px]:p-6 shadow-sm">
          {isEditing ? (
            <div className="flex flex-col gap-4">
              <input
                disabled={savingNote}
                value={title}
                onChange={changeTitle}
                placeholder="笔记标题"
                className="w-full rounded-xl border border-line bg-muted px-4 py-3 text-lg font-bold text-strong outline-none focus:border-accent focus:bg-surface"
              />
              <NoteEditor savingNote={savingNote} value={content} onChange={changeContent} placeholder="笔记内容"
                playbackTime={playbackTime} playerRef={playerRef} canInsertFrame={canInsertFrame} insertionHint={insertionHint} />
            </div>
          ) : (
            <>
              <div className="flex items-center gap-3">
                <span className={`inline-flex items-center rounded-full px-2.5 py-1 text-xs font-bold uppercase tracking-wider ${selectedNote.source === "agent" ? "bg-info-subtle text-info" : "bg-soft text-subtle"}`}>
                  {selectedNote.source === "agent" ? "Agent Note" : "Manual Note"}
                </span>
                <span className="text-xs font-medium text-faint">
                  {formatNoteTimestamp(selectedNote.createdAt)}
                  {selectedNote.updatedAt !== selectedNote.createdAt && " (已编辑)"}
                </span>
              </div>
              <FrameWarning note={selectedNote} />
              <h1 className="mt-4 text-2xl font-bold text-strong">{selectedNote.title}</h1>
              <div className="my-5 h-px w-full bg-soft" />
              <div className="markdown-body mt-2 text-sm text-body [&>div]:gap-0">
                <WorkspaceMarkdownMessage content={selectedNote.content} noteImageContext={noteImageContext} onSeek={onSeek} />
              </div>
            </>
          )}
        </article>
        <WorkspaceConfirmDialog
          open={pendingDeleteNoteId != null}
          title="删除这条笔记？"
          description="删除后无法恢复。"
          confirmLabel="确认删除"
          destructive
          pending={savingNote}
          onCancel={() => setPendingDeleteNoteId(null)}
          onConfirm={confirmDeleteNote}
        />
      </div>
    );
  }

  // ========== 列表视图 (默认) ==========
  return (
    <div className="flex h-full flex-col gap-3 animate-in fade-in slide-in-from-left-4 duration-300 @[480px]:gap-5">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2 px-2">
        <div className="min-w-[7rem] flex-1">
          <h2 className="text-lg font-bold text-strong">全部笔记</h2>
          <p className="mt-0.5 text-xs text-subtle">共 {notes?.notes?.length || 0} 条记录</p>
        </div>
        <div className="ml-auto flex max-w-full flex-wrap justify-end gap-2">
          <button
            type="button"
            onClick={() => setViewState("create")}
            className="inline-flex shrink-0 items-center gap-2 whitespace-nowrap rounded-full bg-inverse px-4 py-2 text-sm font-semibold text-on-accent transition hover:bg-accent hover:shadow-md hover:shadow-accent/20 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-accent/50 focus-visible:ring-offset-2 dark:hover:bg-accent dark:hover:text-strong"
          >
            <Plus size={16} /> 记笔记
          </button>
        </div>
      </div>

      <div className="flex flex-col gap-3">
        {(notes?.notes ?? []).length ? (
          <>
            {(notes?.notes ?? []).map((note) => (
              <NoteListItem key={note.id} note={note} onOpen={openDetail} />
            ))}
          </>
        ) : (
          <div className="mt-4">
            <WorkspaceStateBlock
              title="暂无笔记"
              description="记录个人要点、想法和待办。"
              dashed
            />
          </div>
        )}
      </div>
    </div>
  );
}
