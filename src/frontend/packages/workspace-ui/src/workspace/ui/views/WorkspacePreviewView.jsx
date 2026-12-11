import { useEffect, useRef, useState } from "react";
import {
  WorkspaceNativeSubtitleSettings,
  loadSubtitleEnabledPreference,
  loadSubtitleStylePreference,
  persistSubtitleEnabledPreference,
  persistSubtitleStylePreference,
} from "../WorkspaceNativeSubtitleSettings";
import { WorkspaceSubtitleDisplay } from "../WorkspaceSubtitleDisplay";
import { useNativeFullscreenSubtitles } from "../useNativeFullscreenSubtitles";

export function WorkspacePreviewView({ previewSource, previewSubtitleSource = null, previewSeekRequest }) {
  const previewVideoRef = useRef(null);
  const subtitleTrackRef = useRef(null);
  const [subtitlesEnabled, setSubtitlesEnabledState] = useState(() => loadSubtitleEnabledPreference());
  const [subtitleStyle, setSubtitleStyleState] = useState(() => loadSubtitleStylePreference());
  const setSubtitlesEnabled = (next) => {
    const resolved = Boolean(next);
    setSubtitlesEnabledState(resolved);
    persistSubtitleEnabledPreference(resolved);
  };
  const setSubtitleStyle = (next) => {
    setSubtitleStyleState((current) => {
      const resolved = typeof next === "function" ? next(current) : next;
      persistSubtitleStylePreference(resolved);
      return resolved;
    });
  };
  const updateSubtitleStyle = (next) => setSubtitleStyle((current) => ({ ...current, ...next }));
  const nativeFullscreen = useNativeFullscreenSubtitles({
    videoRef: previewVideoRef,
    subtitleTrackRef,
    subtitleSource: previewSubtitleSource,
    subtitlesEnabled,
    onSubtitlesEnabledChange: setSubtitlesEnabled,
  });

  useEffect(() => {
    if (!previewSeekRequest || !previewVideoRef.current) {
      return;
    }

    const video = previewVideoRef.current;
    const seekTo = () => {
      if (!Number.isFinite(previewSeekRequest.seconds)) {
        return;
      }
      const duration = Number.isFinite(video.duration) ? video.duration : null;
      const nextSeconds =
        duration == null
          ? Math.max(0, previewSeekRequest.seconds)
          : Math.min(Math.max(0, previewSeekRequest.seconds), duration);
      video.currentTime = nextSeconds;
    };

    if (video.readyState >= 1) {
      seekTo();
      return;
    }

    video.addEventListener("loadedmetadata", seekTo, { once: true });
    return () => {
      video.removeEventListener("loadedmetadata", seekTo);
    };
  }, [previewSeekRequest, previewSource]);

  return (
    <div className="flex flex-col gap-3">
      {previewSubtitleSource ? (
        <div className="flex justify-end">
            <WorkspaceNativeSubtitleSettings
              subtitlesEnabled={subtitlesEnabled}
              onSubtitlesEnabledChange={setSubtitlesEnabled}
              style={subtitleStyle}
              onStyleChange={setSubtitleStyle}
            />
        </div>
      ) : null}
      <div className="workspace-elevated-panel relative overflow-hidden rounded-3xl border bg-black shadow-sm">
        <video
          key={previewSource}
          ref={previewVideoRef}
          className="h-full w-full max-h-[72dvh] bg-black"
          controls
          controlsList="nodownload noplaybackrate noremoteplayback"
          disablePictureInPicture
          preload="metadata"
        >
          <source src={previewSource} />
          {previewSubtitleSource ? (
            <track
              ref={subtitleTrackRef}
              kind="subtitles"
              src={previewSubtitleSource}
              srcLang="zh-CN"
              label="中文字幕"
            />
          ) : null}
        </video>
        {!nativeFullscreen ? (
          <WorkspaceSubtitleDisplay
            videoRef={previewVideoRef}
            subtitleTrackRef={subtitleTrackRef}
            subtitleSource={previewSubtitleSource}
            enabled={subtitlesEnabled}
            style={{ ...subtitleStyle, onPositionChange: (position) => updateSubtitleStyle({ position }) }}
          />
        ) : null}
      </div>
    </div>
  );
}
