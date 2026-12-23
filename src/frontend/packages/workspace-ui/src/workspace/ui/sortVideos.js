const videoTitleOrder = new Intl.Collator("zh-CN", { numeric: true, sensitivity: "base" });

// "第38集" → [38], "EP2" → [2], "4.10 连接查询" → [4, 10].
function episodeKey(title) {
  const text = String(title ?? "").normalize("NFKC");
  const match = text.match(/第\s*(\d+)\s*[集话期讲课章节回]/)
    ?? text.match(/(?:^|[^a-z])(?:ep|p)\.?\s*(\d+)/i)
    ?? text.match(/^\s*(\d+(?:[.\-_]\d+)*)/);
  return match ? match[1].split(/[.\-_]/).map(Number) : null;
}

function compareEpisodeKeys(left, right) {
  if (!left || !right) return (left ? 0 : 1) - (right ? 0 : 1);
  for (let index = 0; index < Math.max(left.length, right.length); index += 1) {
    const difference = (left[index] ?? -1) - (right[index] ?? -1);
    if (difference) return difference;
  }
  return 0;
}

// "按集数" follows the source's part order when every video carries one, otherwise the episode
// number in the titles. Mixed lists (B站导入, unrelated uploads) keep the order they came in.
export function sortVideos(videos, mode) {
  const sorted = [...videos];
  if (mode === "title") {
    return sorted.sort((left, right) => videoTitleOrder.compare(left.title ?? "", right.title ?? ""));
  }
  if (mode === "recent") {
    return sorted.sort((left, right) => (Date.parse(right.updatedAt) || 0) - (Date.parse(left.updatedAt) || 0));
  }
  const sourceId = videos[0]?.sourceId;
  if (sourceId && videos.every((video) => video.sourceId === sourceId && video.itemIndex > 0)) {
    return sorted.sort((left, right) => left.itemIndex - right.itemIndex);
  }
  const keys = new Map(videos.map((video) => [video.id, episodeKey(video.title)]));
  const numberedCount = [...keys.values()].filter(Boolean).length;
  if (numberedCount < 2 || numberedCount * 2 < videos.length) {
    return sorted;
  }
  return sorted.sort((left, right) => compareEpisodeKeys(keys.get(left.id), keys.get(right.id)));
}
