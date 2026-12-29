import { useLayoutEffect, useMemo, useRef, useState } from "react";
import { ChevronDown, Play } from "lucide-react";
import { useWorkspaceRuntime } from "../../../runtime/WorkspaceProvider";
import { formatTimestamp } from "../../../shared/lib/time";
import { WorkspaceMarkdownMessage } from "../shared/WorkspaceMarkdownMessage";
import { sortVideos } from "../sortVideos";
import { formatTotalMinutes } from "./WorkspaceStudyPlanView";

const readingPositions = new WeakMap();

function Insights({ items, byId, play }) {
  if (!items?.length) return null;
  return <ul className="mt-4 space-y-3 border-l-2 border-accent/40 pl-4">
    {items.map(({ text, sources }, index) => <li key={index} className="text-sm leading-6 text-body">
      {text}
      <div className="mt-1 flex flex-wrap gap-1.5">
        {sources.map((source, i) => {
          const video = byId.get(source.video_id);
          return video ? <button key={i} type="button" onClick={() => play(video, source)}
            title={source.chapter_title || video.title}
            className="inline-flex max-w-full items-center gap-1 rounded-md bg-accent/10 px-2 py-1 text-xs font-medium text-accent hover:bg-accent/20">
            <Play size={11} className="shrink-0" /><span className="truncate">{video.title}</span>
            {Number.isFinite(source.start_seconds) && <span className="tabular-nums">{formatTimestamp(source.start_seconds)}</span>}
          </button> : <span key={i} className="text-xs text-faint">视频已移除</span>;
        })}
      </div>
    </li>)}
  </ul>;
}

function EpisodeRow({ video, preview, open, play }) {
  const { api } = useWorkspaceRuntime();
  return <section className="flex flex-col gap-3 py-4 @[580px]:flex-row @[580px]:items-center @[580px]:gap-5">
    <div className="min-w-0 flex-1">
      <h3 className="text-[15px] font-semibold leading-6 text-strong">
        <button type="button" onClick={() => open(video.id)} className="text-left hover:text-accent">{video.title}</button>
      </h3>
      {video.processed ? <p className="mt-1 text-sm leading-6 text-body">{preview?.text || video.coreProblem}</p>
        : <button type="button" onClick={() => open(video.id)} className="mt-1 text-xs text-accent">还没有概括 · 查看视频</button>}
    </div>
    {video.processed && preview?.images?.length > 0 && <div className="grid w-full max-w-[19rem] shrink-0 grid-cols-2 gap-2 @[580px]:w-[43%]">
      {preview.images.map(image => {
        const time = Number.isFinite(image.start_seconds) ? formatTimestamp(image.start_seconds) : "";
        return <button type="button" key={image.url} onClick={() => play(video, image)}
          aria-label={`播放 ${video.title} ${time} ${image.chapter_title || ""}`}
          className="relative aspect-video overflow-hidden rounded-lg border border-line bg-soft hover:border-accent">
          <img src={api.resourceUrl(image.url)} loading="lazy" className="size-full object-contain" alt="" />
          {time && <span className="absolute bottom-1 right-1 rounded bg-black/75 px-1 text-[11px] tabular-nums text-white">{time}</span>}
        </button>;
      })}
    </div>}
  </section>;
}

function LegacyIntro({ content, byId, open }) {
  const links = new Map([...byId.values()].filter(v => v.processed).map(v => [v.id, () => open(v.id)]));
  const [intro, ...rest] = content.replace(/\*\*([^*\n]+)：\*\*(?=\S)/g, "**$1**：").split(/\n\s*\n/);
  return <div className="markdown-body">
    <WorkspaceMarkdownMessage content={intro} videoLinks={links} />
    {rest.length > 0 && <details className="mt-2">
      <summary className="cursor-pointer text-sm text-subtle">展开旧版全文</summary>
      <WorkspaceMarkdownMessage content={rest.join("\n\n")} videoLinks={links} />
    </details>}
  </div>;
}

function groupVideos(videos, groups) {
  if (!groups.length) return [{ videos }];
  const buckets = groups.map(group => ({ ...group, videos: [] }));
  const owners = new Map(buckets.flatMap(group => group.episodes.map(id => [id, group])));
  let current = buckets[0];
  for (const video of videos) {
    current = owners.get(video.id) || current;
    current.videos.push(video);
  }
  return buckets.filter(g => g.videos.length);
}

export function DigestReading({ series, digest, onOpen, onPlay }) {
  const { api } = useWorkspaceRuntime();
  const root = useRef(null);
  const payload = digest.payload;
  const videos = useMemo(() => sortVideos(series.videos, "episode"), [series.videos]);
  const byId = new Map(videos.map(v => [v.id, v]));
  const previews = new Map(digest.episodes?.map(e => [e.video_id, e]));
  const groups = groupVideos(videos, payload?.groups || []);
  const long = videos.length > 20;
  const [limits, setLimits] = useState(() => readingPositions.get(api)?.get(series.id)?.limits || {});
  useLayoutEffect(() => {
    const scroll = root.current.closest(".overflow-y-auto");
    if (!scroll) return;
    if (!readingPositions.has(api)) readingPositions.set(api, new Map());
    const positions = readingPositions.get(api);
    scroll.scrollTop = positions.get(series.id)?.top || 0;
    return () => { positions.set(series.id, { top: scroll.scrollTop, limits }); };
  }, [series.id, api, limits]);

  function play(video, source) {
    onPlay(video.id, { seconds: source.start_seconds, chapterTitle: source.chapter_title });
  }

  return <div ref={root} className="@container mt-5 [overflow-wrap:anywhere]">
    {payload ? <>
      <p className="text-base font-medium leading-7 text-strong">{payload.intro}</p>
      <Insights items={payload.insights} byId={byId} play={play} />
    </> : digest.content && <LegacyIntro content={digest.content} byId={byId} open={onOpen} />}
    {groups.map((group, index) => {
      const size = group.videos.length;
      const minutes = Math.ceil(group.videos.reduce((n,v) => n + (v.durationSeconds || 0), 0) / 60);
      const initial = size > 20 ? 10 : size;
      const limit = limits[index] ?? (long && group.title && index > 0 ? 0 : initial);
      const toggle = n => setLimits(current => ({ ...current, [index]: n }));
      return <section key={index} className={group.title ? "mt-6 rounded-2xl border border-line bg-surface px-4 pt-4 @[580px]:px-5" : "mt-5 border-t border-line"}>
        {group.title && <>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="text-lg font-bold text-strong">{group.title}</h2>
            <span className="text-xs text-subtle">{size} 集{minutes > 0 && " · " + formatTotalMinutes(minutes)}</span>
          </div>
          <p className="mt-2 text-sm leading-6 text-body">{group.summary}</p>
          <Insights items={group.insights} byId={byId} play={play} />
          {long && <button type="button" aria-expanded={limit > 0} onClick={() => toggle(limit ? 0 : initial)}
            className="my-3 inline-flex items-center gap-1 text-sm font-medium text-accent">
            {limit ? "收起图文" : `看这 ${size} 集的图文概括`}<ChevronDown size={14} className={limit ? "rotate-180" : ""} />
          </button>}
        </>}
        <div className="divide-y divide-line">
          {group.videos.slice(0, limit).map(video => <EpisodeRow key={video.id} video={video} preview={previews.get(video.id)} open={onOpen} play={play} />)}
        </div>
        {limit > 0 && size > limit && <button type="button" className="mb-4 text-sm font-medium text-accent" onClick={() => toggle(size)}>显示其余 {size - limit} 集</button>}
      </section>;
    })}
  </div>;
}
