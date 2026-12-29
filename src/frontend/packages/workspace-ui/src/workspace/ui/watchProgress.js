import { useEffect, useSyncExternalStore } from "react";
import { buildVideoKey } from "../model/workspaceControllerUtils";

const keyFor = id => "watch-ranges:" + id;
const listeners = new Set();
let revision = 0;
function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useWatchRevision() {
  return useSyncExternalStore(subscribe, () => revision);
}

export function notifyWatchProgressChanged() {
  revision++;
  listeners.forEach(notify => notify());
}

export function unionRanges(ranges) {
  const result = [];
  for (const [start, end] of [...ranges].sort((a,b) => a[0] - b[0])) {
    if (end <= start) continue;
    const last = result.at(-1);
    if (last && start <= last[1]) last[1] = Math.max(last[1], end);
    else result.push([start, end]);
  }
  return result;
}

export function coverage(ranges, intervals) {
  let watched = 0, total = 0;
  for (const [start, end] of unionRanges(intervals)) {
    total += end - start;
    for (const [a, b] of ranges) watched += Math.max(0, Math.min(end,b) - Math.max(start,a));
  }
  return watchStats(watched, total);
}

export function watchStats(watched, total) {
  const complete = total > 0 && watched >= total * 0.98;
  return { watched, total, complete, percent: complete ? 100 : total ? Math.floor(watched / total * 100) : 0 };
}

function read(storage, id) {
  return JSON.parse(storage?.getItem(keyFor(id)) ?? "null");
}

export function videoWatch(storage, seriesId, video) {
  const saved = read(storage, buildVideoKey(seriesId, video.id));
  return saved && coverage(saved.ranges, [[0, saved.duration]]);
}

export function planWatch(storage, seriesId, segments) {
  const byVideo = new Map();
  for (const segment of segments) {
    const id = buildVideoKey(seriesId, segment.video_id);
    if (!byVideo.has(id)) byVideo.set(id, []);
    byVideo.get(id).push([segment.start_seconds, segment.end_seconds]);
  }
  let watched = 0, total = 0;
  for (const [id, intervals] of byVideo) {
    const stats = coverage(read(storage, id)?.ranges ?? [], intervals);
    watched += stats.watched;
    total += stats.total;
  }
  return watchStats(watched, total);
}

// HTMLMediaElement.played excludes seeks, including chapter jumps and resume.
export function usePlayedRanges(ref, id, source, storage) {
  useEffect(() => {
    const media = ref.current;
    if (!media || !storage || !id || !source) return;
    let last = -1;
    function save(event) {
      if (event?.type === "timeupdate" && Math.floor(media.currentTime) === last) return;
      last = Math.floor(media.currentTime);
      const { duration, played } = media;
      if (!Number.isFinite(duration) || !played.length) return;
      const spans = Array.from({length: played.length}, (_,i) => [played.start(i), played.end(i)]);
      const previous = read(storage,id);
      const ranges = unionRanges([...(previous?.ranges ?? []), ...spans]);
      const value = JSON.stringify({ duration, ranges });
      if (value === JSON.stringify(previous)) return;
      storage.setItem(keyFor(id), value);
      notifyWatchProgressChanged();
    }
    const events = ["timeupdate","ended","pause","seeking"];
    events.forEach(name => media.addEventListener(name, save));
    window.addEventListener("pagehide", save);
    return () => {
      events.forEach(name => media.removeEventListener(name, save));
      window.removeEventListener("pagehide", save);
      save();
    };
  }, [ref,id,source,storage]);
}
