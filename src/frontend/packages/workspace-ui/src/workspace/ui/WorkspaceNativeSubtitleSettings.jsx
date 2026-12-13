import { createPortal } from "react-dom";
import { useCallback, useEffect, useRef, useState } from "react";
import { Palette, RotateCcw, Settings2, Type } from "lucide-react";

import { WorkspaceToggleSwitch } from "./shared/WorkspaceSettingsControls";

export const SUBTITLES_ENABLED_STORAGE_KEY = "video-include.subtitles-enabled";
export const SUBTITLE_STYLE_STORAGE_KEY = "video-include.subtitle-style";

export const DEFAULT_SUBTITLE_STYLE = {
  color: "#ffffff",
  backgroundColor: "#111827",
  fontScale: 4.2,
  position: 82,
};

function resolvePreferenceStorage(storage) {
  if (storage && typeof storage.getItem === "function" && typeof storage.setItem === "function") {
    return storage;
  }
  if (typeof window !== "undefined" && window.localStorage) {
    return window.localStorage;
  }
  return null;
}

export function loadSubtitleEnabledPreference(storage, fallback = true) {
  const store = resolvePreferenceStorage(storage);
  if (!store) {
    return fallback;
  }
  try {
    const raw = store.getItem(SUBTITLES_ENABLED_STORAGE_KEY);
    if (raw === "true") return true;
    if (raw === "false") return false;
  } catch {
    // Ignore storage read failures (private mode, restricted storage).
  }
  return fallback;
}

export function persistSubtitleEnabledPreference(enabled, storage) {
  const store = resolvePreferenceStorage(storage);
  if (!store) {
    return;
  }
  try {
    store.setItem(SUBTITLES_ENABLED_STORAGE_KEY, String(Boolean(enabled)));
  } catch {
    // Ignore storage write failures.
  }
}

const subtitleEnabledListeners = new Set();

/** One subtitle on/off switch shared by every player on the page, persisted across visits. */
export function useSubtitleEnabledPreference(storage, fallback = true) {
  const [enabled, setEnabledState] = useState(() => loadSubtitleEnabledPreference(storage, fallback));
  useEffect(() => {
    subtitleEnabledListeners.add(setEnabledState);
    return () => subtitleEnabledListeners.delete(setEnabledState);
  }, []);
  const setEnabled = useCallback((next) => {
    const resolved = Boolean(next);
    persistSubtitleEnabledPreference(resolved, storage);
    subtitleEnabledListeners.forEach((listener) => listener(resolved));
  }, [storage]);
  return [enabled, setEnabled];
}

export function loadSubtitleStylePreference(storage) {
  const store = resolvePreferenceStorage(storage);
  if (!store) {
    return DEFAULT_SUBTITLE_STYLE;
  }
  try {
    const raw = store.getItem(SUBTITLE_STYLE_STORAGE_KEY);
    if (!raw) {
      return DEFAULT_SUBTITLE_STYLE;
    }
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return DEFAULT_SUBTITLE_STYLE;
    }
    return {
      color: typeof parsed.color === "string" ? parsed.color : DEFAULT_SUBTITLE_STYLE.color,
      backgroundColor: typeof parsed.backgroundColor === "string" ? parsed.backgroundColor : DEFAULT_SUBTITLE_STYLE.backgroundColor,
      fontScale: typeof parsed.fontScale === "number" && Number.isFinite(parsed.fontScale)
        ? Math.min(8, Math.max(1, parsed.fontScale))
        : DEFAULT_SUBTITLE_STYLE.fontScale,
      position: typeof parsed.position === "number" && Number.isFinite(parsed.position)
        ? Math.min(92, Math.max(8, parsed.position))
        : DEFAULT_SUBTITLE_STYLE.position,
    };
  } catch {
    return DEFAULT_SUBTITLE_STYLE;
  }
}

export function persistSubtitleStylePreference(style, storage) {
  const store = resolvePreferenceStorage(storage);
  if (!store || !style || typeof style !== "object") {
    return;
  }
  try {
    store.setItem(SUBTITLE_STYLE_STORAGE_KEY, JSON.stringify({
      color: style.color,
      backgroundColor: style.backgroundColor,
      fontScale: style.fontScale,
      position: style.position,
    }));
  } catch {
    // Ignore storage write failures.
  }
}

export function WorkspaceNativeSubtitleSettings({
  subtitlesEnabled,
  onSubtitlesEnabledChange,
  followOverviewPlayback = false,
  onFollowOverviewPlaybackChange,
  style,
  onStyleChange,
}) {
  const [open, setOpen] = useState(false);
  const [panelPosition, setPanelPosition] = useState(null);
  const triggerRef = useRef(null);
  const panelRef = useRef(null);
  const pointerStartedInsideRef = useRef(false);
  const updateStyle = (next) => onStyleChange({ ...style, ...next });
  const colorControls = [
    { id: "color", label: "文字颜色", value: style.color, icon: Type },
    { id: "backgroundColor", label: "背景颜色", value: style.backgroundColor, icon: Palette },
  ];

  useEffect(() => {
    if (!open) {
      return undefined;
    }

    const updatePanelPosition = () => {
      const bounds = triggerRef.current?.getBoundingClientRect();
      if (!bounds) {
        return;
      }
      const panelWidth = Math.min(320, window.innerWidth - 32);
      const left = Math.min(
        Math.max(16, bounds.right - panelWidth),
        window.innerWidth - panelWidth - 16,
      );
      setPanelPosition({ left, top: bounds.bottom + 8, width: panelWidth });
    };
    updatePanelPosition();
    window.addEventListener("resize", updatePanelPosition);
    window.addEventListener("scroll", updatePanelPosition, true);
    return () => {
      window.removeEventListener("resize", updatePanelPosition);
      window.removeEventListener("scroll", updatePanelPosition, true);
    };
  }, [open]);

  useEffect(() => {
    if (!open) {
      return undefined;
    }

    const isInside = (target) => (
      triggerRef.current?.contains(target) || panelRef.current?.contains(target)
    );
    const recordPointerStart = (event) => {
      pointerStartedInsideRef.current = Boolean(isInside(event.target));
    };
    const dismissAfterOutsideClick = (event) => {
      const endedInside = Boolean(isInside(event.target));
      if (!pointerStartedInsideRef.current && !endedInside) {
        setOpen(false);
      }
      pointerStartedInsideRef.current = false;
    };
    const dismissOnEscape = (event) => {
      if (event.key === "Escape") {
        setOpen(false);
      }
    };
    window.addEventListener("pointerdown", recordPointerStart);
    window.addEventListener("pointerup", dismissAfterOutsideClick);
    window.addEventListener("keydown", dismissOnEscape);
    return () => {
      window.removeEventListener("pointerdown", recordPointerStart);
      window.removeEventListener("pointerup", dismissAfterOutsideClick);
      window.removeEventListener("keydown", dismissOnEscape);
    };
  }, [open]);

  return (
    <div>
      <button
        ref={triggerRef}
        type="button"
        aria-label="字幕设置"
        aria-expanded={open}
        title="字幕设置"
        onClick={() => setOpen((current) => !current)}
        className="workspace-mosaic-action"
      >
        <Settings2 size={17} aria-hidden="true" />
      </button>
      {open && panelPosition ? createPortal(
        <div
          ref={panelRef}
          className="workspace-elevated-panel fixed z-[70] max-h-[calc(100dvh-2rem)] overflow-y-auto rounded-3xl border p-4 text-strong shadow-2xl motion-fade-scale"
          style={{ left: panelPosition.left, top: panelPosition.top, width: panelPosition.width }}
        >
          <div className="mb-4 flex items-center justify-between border-b border-line/80 pb-3">
            <div>
              <p className="text-sm font-bold tracking-tight">字幕外观</p>
              <p className="mt-0.5 text-xs text-faint">调整播放时的字幕显示效果</p>
            </div>
            <button
              type="button"
              onClick={() => onStyleChange(DEFAULT_SUBTITLE_STYLE)}
              className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-faint transition-colors hover:bg-accent/10 hover:text-accent dark:hover:bg-accent/15"
              aria-label="恢复默认字幕样式"
              title="恢复默认字幕样式"
            >
              <RotateCcw size={15} aria-hidden="true" />
            </button>
          </div>
          <div className="workspace-muted-panel mb-2 flex items-center justify-between rounded-2xl border px-4 py-3">
            <div>
              <p className="text-sm font-semibold">显示字幕</p>
              <p className="mt-0.5 text-xs text-faint">在播放器中显示当前字幕</p>
            </div>
            <WorkspaceToggleSwitch
              checked={subtitlesEnabled}
              onChange={() => onSubtitlesEnabledChange(!subtitlesEnabled)}
              ariaLabel="显示或隐藏字幕"
            />
          </div>
          {onFollowOverviewPlaybackChange ? (
            <div className="workspace-muted-panel mb-4 flex items-center justify-between rounded-2xl border px-4 py-3">
              <div>
                <p className="text-sm font-semibold">概括跟随播放</p>
                <p className="mt-0.5 text-xs text-faint">播放时自动定位当前原文</p>
              </div>
              <WorkspaceToggleSwitch
                checked={followOverviewPlayback}
                onChange={() => onFollowOverviewPlaybackChange(!followOverviewPlayback)}
                ariaLabel="AI 概括跟随播放"
              />
            </div>
          ) : null}
          <section className="mt-4">
            <p className="mb-2 px-1 text-xs font-bold uppercase tracking-widest text-faint">颜色</p>
            <div className="grid grid-cols-2 gap-2">
              {colorControls.map(({ id, label, value, icon: Icon }) => (
                <label key={id} className="workspace-muted-panel flex cursor-pointer items-center gap-2 rounded-xl border px-3 py-2.5 transition-colors hover:border-accent/40">
                  <Icon size={15} className="shrink-0 text-faint" aria-hidden="true" />
                  <span className="min-w-0 flex-1 text-xs font-semibold">{label}</span>
                  <span className="relative h-6 w-6 shrink-0 overflow-hidden rounded-md border border-line-strong shadow-sm" style={{ backgroundColor: value }}>
                    <input
                      aria-label={`字幕${label}`}
                      type="color"
                      value={value}
                      onChange={(event) => updateStyle({ [id]: event.target.value })}
                      className="absolute inset-[-0.5rem] h-10 w-10 cursor-pointer opacity-0"
                    />
                  </span>
                </label>
              ))}
            </div>
          </section>
          <section className="mt-4 space-y-3">
            <p className="px-1 text-xs font-bold uppercase tracking-widest text-faint">排版</p>
            <label className="workspace-muted-panel block cursor-pointer rounded-2xl border px-4 py-3">
              <span className="mb-2 flex items-center justify-between text-sm font-semibold"><span>字体大小</span><span className="text-accent">{style.fontScale}%</span></span>
              <input aria-label="字幕字体大小" type="range" min="1" max="8" step="0.1" value={style.fontScale} onChange={(event) => updateStyle({ fontScale: Number(event.target.value) })} className="block w-full cursor-pointer accent-accent" />
            </label>
            <label className="workspace-muted-panel block cursor-pointer rounded-2xl border px-4 py-3">
              <span className="mb-2 flex items-center justify-between text-sm font-semibold"><span>字幕位置</span><span className="text-accent">{Math.round(style.position)}%</span></span>
              <input aria-label="字幕位置" type="range" min="8" max="92" value={style.position} onChange={(event) => updateStyle({ position: Number(event.target.value) })} className="block w-full cursor-pointer accent-accent" />
            </label>
          </section>
        </div>,
        document.body,
      ) : null}
    </div>
  );
}
