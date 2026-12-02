import { matchesNarrowViewport } from "../../shared/lib/useNarrowViewport";

export const WORKSPACE_LAYOUT_STORAGE_KEY = "video-include.workspace-layout";

export const WORKSPACE_LAYOUT_LIMITS = {
  sidebarDefaultWidth: 320,
  sidebarExpandedWidth: 380,
  sidebarMinWidth: 260,
  panelMinWidth: 320,
  chatDrawerDefaultWidth: 480,
  chatDrawerMinWidth: 360,
  chatDrawerMaxWidth: 960,
  chatDrawerViewportMaxShare: 0.85,
  contentMinWidth: 480,
};

export const DEFAULT_STUDIO_PANELS = ["preview::default", "ai-summary::default"];
// The series scope opens on the overview: after an import that is where the generated content is.
// It used to open on an empty chat, so new users never saw their summaries.
export const DEFAULT_SERIES_STUDIO_PANELS = ["series-overview::default"];
const LEGACY_SERIES_DEFAULTS = [["ai-chat::default"], ["studio::default"]];
export const STUDIO_PANEL_TYPES = new Set([
  "studio", "preview", "overview", "ai-summary", "mindmap", "knowledge-cards", "study-plan", "courseware", "notes", "ai-chat", "series-overview", "series-mindmap", "series-notes", "series-study-plan",
]);

export function loadWorkspaceLayout(scope = "video", storage=window.localStorage) {
  const defaults = createDefaultWorkspaceLayout(scope);
  if (typeof window === "undefined") {
    return defaults;
  }

  try {
    const raw = storage.getItem(`${WORKSPACE_LAYOUT_STORAGE_KEY}:${scope}`);
    if (!raw) {
      return defaults;
    }
    const parsed = JSON.parse(raw);
    // A layout that is still exactly an old default was never customised, so swap it for the
    // current default (phones: one pane; series: the overview). Custom arrangements are kept.
    if ((matchesNarrowViewport() || scope === "series") && isLegacyDefaultLayout(parsed, scope)) {
      return defaults;
    }
    return normalizeWorkspaceLayout(parsed, scope);
  } catch {
    return defaults;
  }
}

export function persistWorkspaceLayout(layout, scope = "video", storage=window.localStorage) {
  if (typeof window === "undefined") {
    return;
  }
  storage.setItem(`${WORKSPACE_LAYOUT_STORAGE_KEY}:${scope}`, JSON.stringify(layout));
}

export function clampSidebarWidth({ proposedWidth, containerWidth, hasRightPane }) {
  const limits = WORKSPACE_LAYOUT_LIMITS;
  const minimumRemaining = hasRightPane
    ? limits.panelMinWidth
    : limits.contentMinWidth;
  const maxWidth = Math.max(limits.sidebarMinWidth, containerWidth - minimumRemaining);
  return clamp(proposedWidth, limits.sidebarMinWidth, maxWidth);
}

export function clampChatDrawerWidth({ proposedWidth, viewportWidth }) {
  const limits = WORKSPACE_LAYOUT_LIMITS;
  return clamp(
    proposedWidth,
    limits.chatDrawerMinWidth,
    Math.max(limits.chatDrawerMinWidth, Math.min(limits.chatDrawerMaxWidth, viewportWidth * limits.chatDrawerViewportMaxShare)),
  );
}

export function getStudioPanelIds(layout) {
  if (typeof layout === "string") {
    return [layout];
  }
  if (!layout || typeof layout !== "object") {
    return [];
  }
  if (layout.type === "tabs") {
    return Array.isArray(layout.tabs) ? layout.tabs.filter((panelId) => typeof panelId === "string") : [];
  }
  if (layout.type !== "split" || !Array.isArray(layout.children)) {
    return [];
  }
  return layout.children.flatMap(getStudioPanelIds);
}

export function splitStudioPanel(layout, targetPanelId, newPanelId, direction) {
  if (!isSplitDirection(direction) || !targetPanelId || !newPanelId) {
    return layout;
  }
  return insertPanelAdjacentToTarget(layout, targetPanelId, newPanelId, direction) ?? layout;
}

export function removeStudioPanel(layout, panelId, scope, panelTools) {
  return normalizeStudioLayout(removePanelFromLayout(layout, panelId), scope, panelTools);
}

export function getPanelType(panelId) {
  return typeof panelId === "string" ? panelId.split("::", 1)[0] : "studio";
}

export function createPanelId(type) {
  return `${type}::${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`;
}

export function isPanelAllowedForScope(type, scope) {
  if (scope === "series") {
    return ["studio", "ai-chat", "series-overview", "series-mindmap", "series-notes", "series-study-plan"].includes(type);
  }
  return ["studio", "preview", "overview", "ai-summary", "mindmap", "knowledge-cards", "study-plan", "courseware", "notes", "ai-chat"].includes(type);
}

function isLegacyDefaultLayout(value, scope) {
  if (value?.panelTools && Object.keys(value.panelTools).length) {
    return false;
  }
  const layout = value?.studioLayout
    ?? (Array.isArray(value?.studioPanels) ? createBalancedStudioLayout(value.studioPanels) : null);
  const ids = getStudioPanelIds(layout);
  // The series scope has had two earlier defaults: chat-only and the short-lived tool page.
  // Both are untouched defaults, not user arrangements, so they migrate.
  const legacySets = scope === "series" ? LEGACY_SERIES_DEFAULTS : [DEFAULT_STUDIO_PANELS];
  return legacySets.some((legacy) =>
    ids.length === legacy.length && ids.every((id, index) => id === legacy[index]));
}

function createDefaultWorkspaceLayout(scope) {
  // One pane on phones: the split layouts were designed for a desktop-width editor.
  const panels = matchesNarrowViewport()
    ? (scope === "series" ? ["series-overview::default"] : ["ai-summary::default"])
    : (scope === "series" ? DEFAULT_SERIES_STUDIO_PANELS : DEFAULT_STUDIO_PANELS);
  return {
    version: 2,
    sidebarWidth: WORKSPACE_LAYOUT_LIMITS.sidebarDefaultWidth,
    studioLayout: createBalancedStudioLayout(panels),
    panelTools: {},
    chatDrawerWidth: WORKSPACE_LAYOUT_LIMITS.chatDrawerDefaultWidth,
  };
}

function normalizeWorkspaceLayout(value, scope) {
  const defaults = createDefaultWorkspaceLayout(scope);
  const panelTools = normalizePanelTools(value?.panelTools);
  const legacyPanels = normalizeLegacyPanels(value?.studioPanels, scope, panelTools);
  const studioLayout = normalizeStudioLayout(
    value?.studioLayout ?? createBalancedStudioLayout(legacyPanels),
    scope,
    panelTools,
  ) ?? defaults.studioLayout;
  const panelIds = new Set(getStudioPanelIds(studioLayout));

  return {
    version: 2,
    sidebarWidth: normalizeDimension(value?.sidebarWidth, defaults.sidebarWidth),
    studioLayout,
    panelTools: Object.fromEntries(Object.entries(panelTools).filter(([panelId]) => panelIds.has(panelId))),
    chatDrawerWidth: normalizeDimension(value?.chatDrawerWidth, defaults.chatDrawerWidth),
  };
}

function normalizeLegacyPanels(value, scope, panelTools) {
  const defaults = scope === "series" ? DEFAULT_SERIES_STUDIO_PANELS : DEFAULT_STUDIO_PANELS;
  if (!Array.isArray(value)) {
    return defaults;
  }
  const seen = new Set();
  return value.filter((panelId) => {
    if (typeof panelId !== "string" || seen.has(panelId)) {
      return false;
    }
    const toolId = panelTools[panelId] ?? getPanelType(panelId);
    if (!isPanelAllowedForScope(toolId, scope)) {
      return false;
    }
    seen.add(panelId);
    return true;
  });
}

function createBalancedStudioLayout(panels) {
  if (panels.length === 0) {
    return null;
  }
  if (panels.length === 1) {
    return panels[0];
  }
  return {
    type: "split",
    direction: "row",
    children: panels,
  };
}

function normalizeStudioLayout(value, scope, panelTools, seen = new Set()) {
  if (typeof value === "string") {
    const toolId = panelTools[value] ?? getPanelType(value);
    if (!seen.has(value) && isPanelAllowedForScope(toolId, scope)) {
      seen.add(value);
      return value;
    }
    return null;
  }
  if (!value || typeof value !== "object") {
    return null;
  }
  if (value.type === "tabs") {
    const tabs = Array.isArray(value.tabs)
      ? value.tabs.map((panelId) => normalizeStudioLayout(panelId, scope, panelTools, seen)).filter(Boolean)
      : [];
    if (tabs.length === 0) {
      return null;
    }
    if (tabs.length === 1) {
      return tabs[0];
    }
    return {
      type: "tabs",
      tabs,
      activeTabIndex: clampIndex(value.activeTabIndex, tabs.length),
    };
  }
  if (value.type !== "split" || !isSplitDirection(value.direction) || !Array.isArray(value.children)) {
    return null;
  }
  const children = value.children
    .map((child) => normalizeStudioLayout(child, scope, panelTools, seen))
    .filter(Boolean);
  if (children.length === 0) {
    return null;
  }
  if (children.length === 1) {
    return children[0];
  }
  const splitPercentages = normalizeSplitPercentages(value.splitPercentages, children.length);
  return {
    type: "split",
    direction: value.direction,
    children,
    ...(splitPercentages ? { splitPercentages } : {}),
  };
}

function insertPanelAdjacentToTarget(node, targetPanelId, newPanelId, direction) {
  if (typeof node === "string") {
    return node === targetPanelId
      ? createSplit(direction, [node, newPanelId])
      : node;
  }
  if (!node || typeof node !== "object" || node.type === "tabs") {
    return node;
  }
  const directChildIndex = node.children.findIndex((child) => child === targetPanelId);
  if (directChildIndex >= 0 && node.direction === direction) {
    const children = [...node.children];
    children.splice(directChildIndex + 1, 0, newPanelId);
    const splitPercentages = splitPercentageAt(node.splitPercentages, directChildIndex, children.length);
    return { ...node, children, ...(splitPercentages ? { splitPercentages } : {}) };
  }
  return {
    ...node,
    children: node.children.map((child) => insertPanelAdjacentToTarget(child, targetPanelId, newPanelId, direction)),
  };
}

function removePanelFromLayout(node, panelId) {
  if (typeof node === "string") {
    return node === panelId ? null : node;
  }
  if (!node || typeof node !== "object") {
    return null;
  }
  if (node.type === "tabs") {
    const tabs = node.tabs.filter((tab) => tab !== panelId);
    if (tabs.length === 0) {
      return null;
    }
    if (tabs.length === 1) {
      return tabs[0];
    }
    return { ...node, tabs, activeTabIndex: clampIndex(node.activeTabIndex, tabs.length) };
  }
  const children = node.children
    .map((child) => removePanelFromLayout(child, panelId))
    .filter(Boolean);
  if (children.length === 0) {
    return null;
  }
  if (children.length === 1) {
    return children[0];
  }
  const splitPercentages = normalizeSplitPercentages(node.splitPercentages, children.length);
  return { ...node, children, ...(splitPercentages ? { splitPercentages } : {}) };
}

function createSplit(direction, children) {
  return { type: "split", direction, children };
}

function splitPercentageAt(percentages, index, childCount) {
  const existing = normalizeSplitPercentages(percentages, childCount - 1);
  if (!existing) {
    return null;
  }
  const shared = existing[index] / 2;
  const next = [...existing];
  next.splice(index, 1, shared, shared);
  return next;
}

function normalizePanelTools(value) {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    return {};
  }
  return Object.fromEntries(
    Object.entries(value).filter(([panel, tool]) => (
      STUDIO_PANEL_TYPES.has(getPanelType(panel))
      && typeof tool === "string"
      && STUDIO_PANEL_TYPES.has(tool)
    )),
  );
}

function normalizeSplitPercentages(value, childCount) {
  if (!Array.isArray(value) || value.length !== childCount || value.some((item) => typeof item !== "number" || !Number.isFinite(item) || item <= 0)) {
    return null;
  }
  const total = value.reduce((sum, item) => sum + item, 0);
  return total > 0 ? value.map((item) => (item / total) * 100) : null;
}

function normalizeDimension(value, fallback) {
  if (typeof value === "number" && Number.isFinite(value) && value > 0) {
    return Math.round(value);
  }
  return fallback;
}

function clampIndex(value, length) {
  return typeof value === "number" && Number.isInteger(value)
    ? Math.min(Math.max(value, 0), length - 1)
    : 0;
}

function isSplitDirection(value) {
  return value === "row" || value === "column";
}

function clamp(value, min, max) {
  return Math.min(Math.max(Math.round(value), min), max);
}
