function buildRawWorkspaceToolExportActions({ activeSeries, digestAvailable, notes, summary, toolId, selectedVideo, tools }) {
  if (toolId === "series-overview") {
    const actions = buildSeriesExportActions(activeSeries);
    if (!digestAvailable) return actions;
    const url = `/api/series/${encodeURIComponent(activeSeries.id)}/digest/export`;
    return [
      { href: url + "?format=md", enabled: true, label: "全局概括 · Markdown" },
      { href: url + "?format=html", enabled: true, label: "全局概括 · HTML（含画面）" },
      ...actions,
    ];
  }
  if (toolId === "series-mindmap" && activeSeries) {
    return buildMindmapExportActions(`/api/series/${encodeURIComponent(activeSeries.id)}/mindmap/export`);
  }
  if (toolId === "series-study-plan" && activeSeries) {
    return [{ href: `/api/series/${encodeURIComponent(activeSeries.id)}/exports/study-plan.md`, enabled: true, label: "学习计划导出" }];
  }
  if (!activeSeries || !selectedVideo) {
    return [];
  }
  if (toolId === "preview") {
    return [{
      href: videoExportUrl(activeSeries.id, selectedVideo.id, "video"),
      enabled: selectedVideo.status !== "source_missing",
      label: "视频导出",
      disabledReason: "媒体文件不可用，无法导出",
    }];
  }
  if (toolId === "overview") {
    const overviewGenerated = tools?.overview?.generated === true;
    const screenshotsGenerated = Array.isArray(summary?.chapters) && summary.chapters.some((chapter) => chapter.image_url);
    const hasTranscript = selectedVideo.hasTranscript === true;
    const needsSummary = hasTranscript ? "只获取了字幕，生成 AI 概括后才能导出" : "AI 概括生成后才能导出";
    return [
      { href: videoExportUrl(activeSeries.id, selectedVideo.id, "summary"), enabled: overviewGenerated, label: "概括导出", disabledReason: needsSummary },
      { href: videoExportUrl(activeSeries.id, selectedVideo.id, "summary-with-screenshots.zip"), enabled: screenshotsGenerated, label: "概括与截图导出", disabledReason: hasTranscript ? "只获取了字幕，生成 AI 概括和章节截图后才能导出" : "AI 概括和章节截图生成后才能导出" },
      { href: videoExportUrl(activeSeries.id, selectedVideo.id, "transcript"), enabled: hasTranscript, label: "转写导出", disabledReason: "获取字幕后才能导出" },
      { href: videoExportUrl(activeSeries.id, selectedVideo.id, "subtitles.srt"), enabled: hasTranscript, label: "SRT 字幕导出", disabledReason: "获取字幕后才能导出" },
      { href: videoExportUrl(activeSeries.id, selectedVideo.id, "mixed"), enabled: overviewGenerated && hasTranscript, label: "混合导出", disabledReason: needsSummary },
    ];
  }
  if (toolId === "ai-summary") {
    return [{
      href: videoExportUrl(activeSeries.id, selectedVideo.id, "ai-summary"),
      enabled: tools?.aiSummary?.generated === true,
      label: "AI 概括导出",
      disabledReason: "AI 概括生成后才能导出",
    }];
  }
  if (toolId === "knowledge-cards") {
    return [{ href: videoExportUrl(activeSeries.id, selectedVideo.id, "knowledge-cards"), enabled: tools?.knowledgeCards?.generated === true, label: "知识卡片导出", disabledReason: "知识卡片生成后才能导出" }];
  }
  if (toolId === "study-plan") {
    return []; // 视频页显示的是课程计划的一部分，在课程计划里导出。
  }
  if (toolId === "courseware") {
    return [{
      href: videoExportUrl(activeSeries.id, selectedVideo.id, "courseware.pdf"),
      enabled: tools?.courseware?.generated === true,
      label: "课件 PDF 导出",
      disabledReason: "课件生成后才能导出",
    }];
  }

  if (toolId === "mindmap") {
    return buildMindmapExportActions(`/api/videos/${encodeURIComponent(activeSeries.id)}/${encodeURIComponent(selectedVideo.id)}/mindmap/export`);
  }
  if (toolId === "notes") {
    return [{ href: videoExportUrl(activeSeries.id, selectedVideo.id, "notes"), enabled: Boolean(notes?.notes?.length), label: "笔记导出", disabledReason: "有笔记后才能导出" }];
  }
  return [];
}

function buildMindmapExportActions(baseUrl) {
  return [
    { href: `${baseUrl}?format=md`, enabled: true, label: "Markdown (.md)" },
    { href: `${baseUrl}?format=html`, enabled: true, label: "HTML (.html)" },
  ];
}

function buildSeriesExportActions(activeSeries) {
  if (!activeSeries) return [];
  return [
    { href: seriesExportUrl(activeSeries.id, "mixed"), enabled: true, label: "AI 概括混合导出" },
    { href: seriesExportUrl(activeSeries.id, "knowledge-cards"), enabled: true, label: "知识卡片导出" },
    { href: seriesExportUrl(activeSeries.id, "mindmaps"), enabled: true, label: "导图导出" },
  ];
}

function videoExportUrl(seriesId, videoId, exportName) {
  if (exportName === "video" || exportName.endsWith(".zip") || exportName.endsWith(".srt") || exportName.endsWith(".pdf")) {
    return `/api/videos/${encodeURIComponent(seriesId)}/${encodeURIComponent(videoId)}/exports/${exportName}`;
  }
  return `/api/videos/${encodeURIComponent(seriesId)}/${encodeURIComponent(videoId)}/exports/${exportName}.md`;
}

function seriesExportUrl(seriesId, exportName) {
  return `/api/series/${encodeURIComponent(seriesId)}/exports/${exportName}.zip`;
}

export function buildWorkspaceToolExportActions(options){
 const allowed=options.allowedExports?.[options.toolId];
 return buildRawWorkspaceToolExportActions(options)
  .filter(action=>!allowed||allowed.some(name=>action.href.split('/').pop()===name))
  .map(action=>({...action,href:options.resourceUrl?options.resourceUrl(action.href):action.href}));
}
