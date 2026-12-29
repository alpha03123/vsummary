import { formatTimestamp } from "../../../shared/lib/time";
import {useWorkspaceRuntime} from "../../../runtime/WorkspaceProvider";
import { createContext, useContext, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import rehypeKatex from "rehype-katex";
import ReactMarkdown, {defaultUrlTransform} from "react-markdown";
import remarkGfm from "remark-gfm";
import remarkMath from "remark-math";

const CITATION_PREVIEW_TEXT_MAX_LENGTH = 300;
const CITATION_PREVIEW_WIDTH = 360;
const CITATION_PREVIEW_ESTIMATED_MAX_HEIGHT = 260;
const CITATION_PREVIEW_GAP = 8;
const CITATION_PREVIEW_VIEWPORT_PADDING = 16;
const THINK_BLOCK_PATTERN = /<think>([\s\S]*?)(?:<\/think>|$)/gi;
const NOTE_MARKER_PATTERN = /\[\[(IMG|TIME):(\d+(?::\d{2}){1,2}(?:\.\d+)?|\d+(?:\.\d+)?)\]\]/g;
const MarkdownRenderContext = createContext(null);

function normalizeCitations(citations) {
  if (!Array.isArray(citations)) {
    return [];
  }
  return citations.filter((citation) => citation && typeof citation === "object" && typeof citation.id === "string");
}

function truncateCitationText(text) {
  if (typeof text !== "string") {
    return "";
  }
  const normalizedText = text.trim();
  if (normalizedText.length <= CITATION_PREVIEW_TEXT_MAX_LENGTH) {
    return normalizedText;
  }
  return `${normalizedText.slice(0, CITATION_PREVIEW_TEXT_MAX_LENGTH).trimEnd()}...`;
}

function injectCitationLinks(content, citations) {
  if (typeof content !== "string" || !content) {
    return "";
  }
  if (!citations.length) {
    return content;
  }
  const citationIds = new Set(citations.map((citation) => citation.id));
  return content.replace(/\[(\d+(?:\.\d+)?)\]/g, (match, citationId) => {
    if (!citationIds.has(citationId)) {
      return match;
    }
    return `[${citationId}](#citation-${citationId})`;
  });
}

function normalizeMathDelimiters(content) {
  if (typeof content !== "string" || !content) {
    return "";
  }
  return content
    .replace(/\\\[([\s\S]*?)\\\]/g, (_match, expression) => `\n\n$$\n${expression.trim()}\n$$\n\n`)
    .replace(/\\\(([\s\S]*?)\\\)/g, (_match, expression) => `$${expression.trim()}$`)
    .replace(/^[ \t]*\[\s*([^\]\n]*(?:\\[A-Za-z]+|[A-Za-z]\([^)]*\)|[A-Za-z]\s*[=+\-*/^]|[=+\-*/^]\s*[A-Za-z]|[{}_^])[^\]\n]*)\s*\][ \t]*$/gm, (_match, expression) => `$$\n${expression.trim()}\n$$`);
}

function splitThinkBlocks(content) {
  if (typeof content !== "string" || !content) {
    return [];
  }
  const parts = [];
  let cursor = 0;
  let match;
  THINK_BLOCK_PATTERN.lastIndex = 0;
  while ((match = THINK_BLOCK_PATTERN.exec(content)) !== null) {
    if (match.index > cursor) {
      parts.push({ type: "answer", content: content.slice(cursor, match.index) });
    }
    parts.push({ type: "think", content: match[1] ?? "", isOpen: !match[0].toLowerCase().endsWith("</think>") });
    cursor = THINK_BLOCK_PATTERN.lastIndex;
  }
  if (cursor < content.length) {
    parts.push({ type: "answer", content: content.slice(cursor) });
  }
  return parts.filter((part) => part.content.trim());
}

function formatCitationSlot(slot) {
  if (!slot || typeof slot !== "object") {
    return "";
  }
  const parts = [];
  if (typeof slot.video_title === "string" && slot.video_title.trim()) {
    parts.push(slot.video_title.trim());
  } else if (typeof slot.video_id === "string" && slot.video_id.trim()) {
    parts.push(slot.video_id.trim());
  }
  if (typeof slot.chapter_id === "string" && slot.chapter_id.trim()) {
    parts.push(slot.chapter_id.trim());
  }
  if (typeof slot.start_seconds === "number") {
    const end = typeof slot.end_seconds === "number" ? `-${Math.round(slot.end_seconds)}s` : "";
    parts.push(`${Math.round(slot.start_seconds)}s${end}`);
  }
  if (typeof slot.url === "string" && slot.url.trim()) {
    parts.push(slot.url.trim());
  }
  return parts.join(" · ");
}

function buildCitationPreview(citation) {
  if (!citation || typeof citation !== "object") {
    return null;
  }
  const slots = Array.isArray(citation.slots) ? citation.slots.filter((slot) => slot && typeof slot === "object") : [];
  const firstSlot = slots[0] ?? null;
  const textSlot = slots.find((slot) => typeof slot.text === "string" && slot.text.trim()) ?? firstSlot;
  const detail = formatCitationSlot(firstSlot);
  const text = truncateCitationText(textSlot?.text);
  const url = typeof firstSlot?.url === "string" ? firstSlot.url.trim() : "";
  return {
    title: `[${citation.id}] ${citation.label}`,
    sourceType: typeof citation.source_type === "string" ? citation.source_type : "",
    detail,
    text,
    url,
  };
}

function buildCitationReference(citation) {
  if (!citation || typeof citation !== "object") {
    return null;
  }
  const slots = Array.isArray(citation.slots) ? citation.slots.filter((slot) => slot && typeof slot === "object") : [];
  const videoSlot = slots.find((slot) => slot.target_type === "video" && typeof slot.start_seconds === "number");
  const summarySlot = slots.find((slot) => slot.target_type === "summary");
  const locationSlot = videoSlot ?? summarySlot;
  if (!locationSlot) {
    return null;
  }
  const transcriptSlot = slots.find((slot) => slot.target_type === "transcript" && typeof slot.text === "string" && slot.text.trim());
  const matchedText = transcriptSlot?.text?.trim() ?? "";
  const videoId = typeof locationSlot.video_id === "string" ? locationSlot.video_id.trim() : "";
  const chapterId = typeof locationSlot.chapter_id === "string" ? locationSlot.chapter_id.trim() : "";
  return {
    ...(videoId ? { videoId } : {}),
    ...(chapterId ? { chapterId } : {}),
    seconds: typeof locationSlot.start_seconds === "number" ? locationSlot.start_seconds : null,
    endSeconds: typeof locationSlot.end_seconds === "number" ? locationSlot.end_seconds : null,
    matchedText,
    chapterTitle: typeof locationSlot.video_title === "string" ? locationSlot.video_title.trim() : "",
    query: "",
  };
}

function resolveCitationPreviewPosition(anchor) {
  const rect = anchor.getBoundingClientRect();
  const viewportWidth = window.innerWidth || document.documentElement.clientWidth || CITATION_PREVIEW_WIDTH;
  const viewportHeight = window.innerHeight || document.documentElement.clientHeight || CITATION_PREVIEW_ESTIMATED_MAX_HEIGHT;
  const maxLeft = Math.max(
    CITATION_PREVIEW_VIEWPORT_PADDING,
    viewportWidth - CITATION_PREVIEW_WIDTH - CITATION_PREVIEW_VIEWPORT_PADDING,
  );
  const belowTop = rect.bottom + CITATION_PREVIEW_GAP;
  const aboveTop = rect.top - CITATION_PREVIEW_ESTIMATED_MAX_HEIGHT - CITATION_PREVIEW_GAP;
  const shouldShowBelow = viewportHeight - belowTop >= CITATION_PREVIEW_ESTIMATED_MAX_HEIGHT;
  const preferredLeft = rect.left;
  return {
    left: Math.min(Math.max(preferredLeft, CITATION_PREVIEW_VIEWPORT_PADDING), maxLeft),
    top: shouldShowBelow ? belowTop : Math.max(CITATION_PREVIEW_VIEWPORT_PADDING, aboveTop),
    anchorTop: rect.top,
    placement: shouldShowBelow ? "below" : "above",
  };
}

function CitationPreviewCard({ preview, position }) {
  const cardRef = useRef(null);
  const [measuredTop, setMeasuredTop] = useState(position.top);

  useLayoutEffect(() => {
    if (position.placement !== "above" || cardRef.current === null) {
      setMeasuredTop(position.top);
      return;
    }
    const cardHeight = cardRef.current.getBoundingClientRect().height;
    setMeasuredTop(Math.max(
      CITATION_PREVIEW_VIEWPORT_PADDING,
      position.anchorTop - cardHeight - CITATION_PREVIEW_GAP,
    ));
  }, [position]);

  return createPortal(
    <span
      ref={cardRef}
      className="pointer-events-none fixed z-50 w-[22.5rem] rounded-2xl border border-line/90 bg-surface/95 px-4 py-3 text-left text-xs text-subtle shadow-xl shadow-stone-900/10 backdrop-blur dark:shadow-black/30"
      style={{ left: `${position.left}px`, top: `${measuredTop}px` }}
    >
      <span className="block font-semibold text-strong">{preview.title}</span>
      {preview.sourceType ? (
        <span className="mt-1 block text-xs uppercase tracking-wide text-faint">{preview.sourceType}</span>
      ) : null}
      {preview.detail ? (
        <span className="mt-2 block text-xs text-subtle">{preview.detail}</span>
      ) : null}
      {preview.text ? (
        <span className="mt-2 block leading-relaxed text-subtle">{preview.text}</span>
      ) : null}
      {preview.url ? (
        <span className="mt-2 block break-all text-xs text-accent">{preview.url}</span>
      ) : null}
    </span>,
    document.body,
  );
}

function CitationLink({ href, children, preview, citationReference, onOpenCitationReference, ...props }) {
  const [position, setPosition] = useState(null);

  function showPreview(event) {
    if (!preview) {
      return;
    }
    setPosition(resolveCitationPreviewPosition(event.currentTarget));
  }

  function hidePreview() {
    setPosition(null);
  }

  function handleClick(event) {
    event.preventDefault();
    if (citationReference) {
      onOpenCitationReference?.(citationReference);
    }
  }

  return (
    <span className="inline-flex align-baseline">
      <a
        {...props}
        href={href}
        onClick={handleClick}
        onMouseEnter={showPreview}
        onMouseLeave={hidePreview}
        onFocus={showPreview}
        onBlur={hidePreview}
        className="citation-marker ml-1 inline-flex h-5 min-w-5 items-center justify-center rounded-full bg-inverse/10 px-1.5 text-xs font-semibold leading-none text-strong no-underline shadow-none transition-colors hover:bg-inverse/16 focus:bg-inverse/16 focus:outline-none"
      >
        {children}
      </a>
      {preview && position ? <CitationPreviewCard preview={preview} position={position} /> : null}
    </span>
  );
}

function MarkdownLink({ node: _node, href, children, ...props }) {
  const { citationMap, onOpenCitationReference, onSeek, videoLinks } = useContext(MarkdownRenderContext);
  if (videoLinks && href?.startsWith("#video-")) {
    const open = videoLinks.get(href.slice("#video-".length));
    return open ? <button type="button" title="打开这一集" className="mx-0.5 max-w-full rounded-md bg-accent/10 px-1.5 text-left text-[0.9em] font-medium leading-6 text-accent transition-colors hover:bg-accent/20" onClick={open}>{children}</button> : <span>{children}</span>;
  }
  const timestamp = /^#note-time-(\d+(?:\.\d+)?)$/.exec(href);
  if (timestamp) {
    if (!onSeek) return <span>{children}</span>;
    return (
      <button type="button" onClick={() => onSeek({ seconds: Number(timestamp[1]) })}
        className="inline-flex items-center rounded-md bg-accent/10 px-1.5 font-medium tabular-nums text-accent hover:bg-accent/20">
        {children}
      </button>
    );
  }
  if (typeof href === "string" && href.startsWith("#citation-")) {
    const citationId = href.replace("#citation-", "");
    const citation = citationMap.get(citationId);
    return (
      <CitationLink
        {...props}
        href={href}
        preview={buildCitationPreview(citation)}
        citationReference={buildCitationReference(citation)}
        onOpenCitationReference={onOpenCitationReference}
      >
        {children}
      </CitationLink>
    );
  }
  return (
    <a
      {...props}
      href={href}
      target="_blank"
      rel="noreferrer"
      className="text-accent hover:text-accent/80 hover:underline"
    >
      {children}
    </a>
  );
}

function ThinkBlock({ content, isThinking }) {
  const [expanded, setExpanded] = useState(false);
  return (
    <section className="rounded-2xl border border-line bg-muted/70 px-4 py-3 text-sm text-subtle">
      <button
        type="button"
        aria-expanded={expanded}
        onClick={() => setExpanded((value) => !value)}
        className="flex w-full items-center justify-between text-left text-xs font-bold uppercase tracking-wide text-subtle"
      >
        思考过程
        {isThinking ? <span className="ml-auto mr-3 font-normal text-faint">思考中</span> : null}
        <span aria-hidden="true">{expanded ? "收起" : "展开"}</span>
      </button>
      {expanded ? <div className="mt-3 whitespace-pre-wrap leading-6">{content.trim()}</div> : null}
    </section>
  );
}

function normalizeImageSeconds(value) {
  const parts = String(value).split(":");
  if (parts.length === 1) return Number(parts[0]);
  if (parts.length === 2) return Number(parts[0]) * 60 + Number(parts[1]);
  if (parts.length === 3) return Number(parts[0]) * 3600 + Number(parts[1]) * 60 + Number(parts[2]);
  return NaN;
}

function normalizeFrameKey(seconds) {
  return String(Math.round(seconds * 1000) / 1000).replace(/\.0+$/, "");
}

function NoteFrameImage({ src, alt, seconds, onSeek, onOpenTranscriptAtTime, ...props }) {
  const [failed, setFailed] = useState(false);
  if (failed) {
    return <span className="block rounded-xl border border-warning-border bg-warning-subtle px-3 py-2 text-sm text-warning">此处插图不可用：{formatTimestamp(seconds)} 的视频画面无法加载</span>;
  }
  return (
    <button
      type="button"
      onClick={() => {
        const request = { seconds };
        if (onOpenTranscriptAtTime) {
          onOpenTranscriptAtTime(request);
          return;
        }
        onSeek?.(request);
      }}
      className="note-frame-trigger group block w-full overflow-hidden rounded-xl border border-line bg-muted text-left"
      title={`跳转到 ${formatTimestamp(seconds)}`}
    >
      <img {...props} src={src} alt={alt} onError={() => setFailed(true)} className="note-frame-image aspect-video w-full object-cover" />
    </button>
  );
}

function MarkdownImage({ node: _node, src, alt, title, ...props }) {
  const { onSeek, onOpenTranscriptAtTime } = useContext(MarkdownRenderContext);
  const seconds = typeof title === "string" && title.startsWith("seek:")
    ? Number(title.slice("seek:".length))
    : NaN;
  if (Number.isFinite(seconds)) {
    return <NoteFrameImage key={src} {...props} src={src} alt={alt} seconds={seconds} onSeek={onSeek} onOpenTranscriptAtTime={onOpenTranscriptAtTime} />;
  }
  return <img {...props} src={src} alt={alt} />;
}

function MarkdownHeading({ node, children, level, ...props }) {
  const { headingIds } = useContext(MarkdownRenderContext);
  const line = node?.position?.start?.line;
  const id = Number.isInteger(line) ? headingIds?.[line] : undefined;
  const Tag = `h${level}`;
  return <Tag {...props} id={id}>{children}</Tag>;
}

function MarkdownHeadingOne(props) {
  return <MarkdownHeading {...props} level={1} />;
}

function MarkdownHeadingTwo(props) {
  return <MarkdownHeading {...props} level={2} />;
}

function MarkdownHeadingThree(props) {
  return <MarkdownHeading {...props} level={3} />;
}

function MarkdownHeadingFour(props) {
  return <MarkdownHeading {...props} level={4} />;
}

const MARKDOWN_COMPONENTS = {
  a: MarkdownLink,
  img: MarkdownImage,
  h1: MarkdownHeadingOne,
  h2: MarkdownHeadingTwo,
  h3: MarkdownHeadingThree,
  h4: MarkdownHeadingFour,
};

function replaceNoteMarkers(content, noteImageContext) {
  if (!noteImageContext || typeof content !== "string") return content;
  return content.replace(NOTE_MARKER_PATTERN, (raw, kind, timestamp) => {
    const seconds = normalizeImageSeconds(timestamp);
    if (!Number.isFinite(seconds) || seconds < 0 || seconds > noteImageContext.durationSeconds) {
      return `${kind === "IMG" ? "此处插图不可用" : "时间不可用"}：${timestamp} 超出视频时长`;
    }
    if (kind === "TIME") return `[${formatTimestamp(seconds)}](#note-time-${normalizeFrameKey(seconds)})`;
    const filename = `${normalizeFrameKey(seconds)}.jpg`;
    const src = `/api/videos/${encodeURIComponent(noteImageContext.seriesId)}/${encodeURIComponent(noteImageContext.videoId)}/frames/${encodeURIComponent(filename)}`;
    return `![视频画面（${formatTimestamp(seconds)}）](${src} "seek:${seconds}")`;
  });
}

function MarkdownSegment({ videoLinks, content, citations, headingIds, onOpenCitationReference, noteImageContext, onSeek, onOpenTranscriptAtTime }) {
  const {api}=useWorkspaceRuntime();
  const normalizedCitations = useMemo(() => normalizeCitations(citations), [citations]);
  const renderedContent = useMemo(
    () => injectCitationLinks(normalizeMathDelimiters(replaceNoteMarkers(content, noteImageContext)), normalizedCitations),
    [content, noteImageContext, normalizedCitations],
  );
  const citationMap = useMemo(() => new Map(normalizedCitations.map((citation) => [citation.id, citation])), [normalizedCitations]);
  const renderContext = useMemo(
    () => ({ videoLinks, citationMap, headingIds, onOpenCitationReference, onSeek, onOpenTranscriptAtTime }),
    [videoLinks, citationMap, headingIds, onOpenCitationReference, onSeek, onOpenTranscriptAtTime],
  );
  return (
    <MarkdownRenderContext.Provider value={renderContext}>
      <ReactMarkdown urlTransform={url=>url.startsWith("/api/")?api.resourceUrl(url):defaultUrlTransform(url)}
        remarkPlugins={[remarkGfm, remarkMath]}
        rehypePlugins={[rehypeKatex]}
        components={MARKDOWN_COMPONENTS}
      >
        {renderedContent}
      </ReactMarkdown>
    </MarkdownRenderContext.Provider>
  );
}

export function WorkspaceMarkdownMessage({ videoLinks, content, isStreaming = false, citations = null, headingIds = null, onOpenCitationReference, noteImageContext = null, onSeek = null, onOpenTranscriptAtTime = null }) {
  const parts = splitThinkBlocks(content);
  return (
    <div className="flex flex-col gap-4">
      {(parts.length ? parts : [{ type: "answer", content }]).map((part, index) => (
        part.type === "think" ? (
          <ThinkBlock key={`${part.type}-${index}`} content={part.content} isThinking={isStreaming && part.isOpen} />
        ) : (
          <MarkdownSegment
            key={`${part.type}-${index}`}
            videoLinks={videoLinks}
            content={part.content}
            citations={citations}
            headingIds={headingIds}
            onOpenCitationReference={onOpenCitationReference}
            noteImageContext={noteImageContext}
            onSeek={onSeek}
            onOpenTranscriptAtTime={onOpenTranscriptAtTime}
          />
        )
      ))}
    </div>
  );
}
