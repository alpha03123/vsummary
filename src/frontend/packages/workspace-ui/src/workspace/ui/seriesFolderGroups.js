const SERIES_FOLDERS_STORAGE_PREFIX = "video-include.series-folders";

export const EMPTY_SERIES_FOLDERS = Object.freeze({
  folders: [],
  videoFolderMap: {},
});

function resolveStorage(storage) {
  if (storage && typeof storage.getItem === "function" && typeof storage.setItem === "function") {
    return storage;
  }
  if (typeof window !== "undefined" && window.localStorage) {
    return window.localStorage;
  }
  return null;
}

function storageKey(seriesId) {
  return `${SERIES_FOLDERS_STORAGE_PREFIX}:${seriesId}`;
}

export function normalizeSeriesFolders(raw) {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    return { folders: [], videoFolderMap: {} };
  }
  const seenIds = new Set();
  const folders = Array.isArray(raw.folders)
    ? raw.folders
        .filter((item) => item && typeof item === "object" && typeof item.id === "string" && item.id.trim() && typeof item.name === "string" && item.name.trim())
        .filter((item) => {
          if (seenIds.has(item.id)) return false;
          seenIds.add(item.id);
          return true;
        })
        .map((item) => ({
          id: item.id,
          name: item.name.trim(),
          collapsed: Boolean(item.collapsed),
        }))
    : [];
  const validFolderIds = new Set(folders.map((folder) => folder.id));
  const videoFolderMap = {};
  if (raw.videoFolderMap && typeof raw.videoFolderMap === "object" && !Array.isArray(raw.videoFolderMap)) {
    for (const [videoId, folderId] of Object.entries(raw.videoFolderMap)) {
      if (typeof videoId === "string" && typeof folderId === "string" && validFolderIds.has(folderId)) {
        videoFolderMap[videoId] = folderId;
      }
    }
  }
  return { folders, videoFolderMap };
}

export function loadSeriesFolders(seriesId, storage) {
  if (!seriesId) {
    return { folders: [], videoFolderMap: {} };
  }
  const store = resolveStorage(storage);
  if (!store) {
    return { folders: [], videoFolderMap: {} };
  }
  try {
    const raw = store.getItem(storageKey(seriesId));
    if (!raw) {
      return { folders: [], videoFolderMap: {} };
    }
    return normalizeSeriesFolders(JSON.parse(raw));
  } catch {
    return { folders: [], videoFolderMap: {} };
  }
}

export function persistSeriesFolders(seriesId, folderState, storage) {
  if (!seriesId) {
    return;
  }
  const store = resolveStorage(storage);
  if (!store) {
    return;
  }
  try {
    const normalized = normalizeSeriesFolders(folderState);
    if (normalized.folders.length === 0) {
      store.removeItem?.(storageKey(seriesId));
      return;
    }
    store.setItem(storageKey(seriesId), JSON.stringify(normalized));
  } catch {
    // Ignore storage quota or restricted storage errors.
  }
}

export function createSeriesFolder(state, name, videoIds = []) {
  const trimmed = typeof name === "string" ? name.trim() : "";
  if (!trimmed) {
    return state;
  }
  const id = `fld_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 7)}`;
  const nextMap = { ...state.videoFolderMap };
  for (const videoId of videoIds) {
    if (typeof videoId === "string" && videoId) {
      nextMap[videoId] = id;
    }
  }
  return {
    folders: [...state.folders, { id, name: trimmed, collapsed: false }],
    videoFolderMap: nextMap,
  };
}

export function assignVideosToSeriesFolder(state, folderId, videoIds = []) {
  const nextMap = { ...state.videoFolderMap };
  const validFolder = folderId && state.folders.some((folder) => folder.id === folderId);
  for (const videoId of videoIds) {
    if (typeof videoId !== "string" || !videoId) continue;
    if (validFolder) {
      nextMap[videoId] = folderId;
    } else {
      delete nextMap[videoId];
    }
  }
  return {
    ...state,
    videoFolderMap: nextMap,
  };
}

export function renameSeriesFolder(state, folderId, nextName) {
  const trimmed = typeof nextName === "string" ? nextName.trim() : "";
  if (!trimmed) {
    return state;
  }
  return {
    ...state,
    folders: state.folders.map((folder) =>
      folder.id === folderId ? { ...folder, name: trimmed } : folder,
    ),
  };
}

export function toggleSeriesFolderCollapsed(state, folderId) {
  return {
    ...state,
    folders: state.folders.map((folder) =>
      folder.id === folderId ? { ...folder, collapsed: !folder.collapsed } : folder,
    ),
  };
}

export function dissolveSeriesFolder(state, folderId) {
  const nextMap = {};
  for (const [videoId, assignedFolderId] of Object.entries(state.videoFolderMap)) {
    if (assignedFolderId !== folderId) {
      nextMap[videoId] = assignedFolderId;
    }
  }
  return {
    folders: state.folders.filter((folder) => folder.id !== folderId),
    videoFolderMap: nextMap,
  };
}

export function pruneSeriesFoldersVideos(state, validVideoIds) {
  const validSet = validVideoIds instanceof Set ? validVideoIds : new Set(validVideoIds);
  let changed = false;
  const nextMap = {};
  for (const [videoId, folderId] of Object.entries(state.videoFolderMap)) {
    if (validSet.has(videoId)) {
      nextMap[videoId] = folderId;
    } else {
      changed = true;
    }
  }
  return changed ? { ...state, videoFolderMap: nextMap } : state;
}

const VIDEO_SORT_STORAGE_PREFIX = "video-include.video-sort";
const VIDEO_SORT_MODES = new Set(["episode", "title", "recent"]);

export function loadVideoSort(seriesId, storage) {
  const store = seriesId ? resolveStorage(storage) : null;
  try {
    const saved = store?.getItem(`${VIDEO_SORT_STORAGE_PREFIX}:${seriesId}`);
    return VIDEO_SORT_MODES.has(saved) ? saved : "episode";
  } catch {
    return "episode";
  }
}

export function persistVideoSort(seriesId, mode, storage) {
  const store = seriesId ? resolveStorage(storage) : null;
  try {
    store?.setItem(`${VIDEO_SORT_STORAGE_PREFIX}:${seriesId}`, mode);
  } catch {
    // Ignore storage quota or restricted storage errors.
  }
}
