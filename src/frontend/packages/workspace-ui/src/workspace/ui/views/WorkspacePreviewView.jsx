import { useEffect, useRef, useState } from "react";
import {
  WorkspaceNativeSubtitleSettings,
  loadSubtitleStylePreference,
  useSubtitleEnabledPreference,
  persistSubtitleStylePreference,
} from "../WorkspaceNativeSubtitleSettings";
import { WorkspaceSubtitleDisplay } from "../WorkspaceSubtitleDisplay";
import { useNativeFullscreenSubtitles } from "../useNativeFullscreenSubtitles";
import { useVideoProgress, useVideoVolume } from "../workspacePlaybackPreferences";
import { PlayerFrame } from "../PlayerFrame";
import { usePlayedRanges } from "../watchProgress";
import { buildVideoKey } from "../../model/workspaceControllerUtils";

export function WorkspacePreviewView({
  previewSource,
  previewSubtitleSource = null,
  previewSeekRequest,
  seriesId,
  videoId,
  preferenceStorage = window.localStorage,
}) {
  const previewVideoRef = useRef(null);
  const subtitleTrackRef = useRef(null);
  const [subtitlesEnabled, setSubtitlesEnabled] = useSubtitleEnabledPreference(preferenceStorage);
  const [subtitleStyle, setSubtitleStyleState] = useState(() => loadSubtitleStylePreference(preferenceStorage));
  const setSubtitleStyle = (next) => {
    setSubtitleStyleState((current) => {
      const resolved = typeof next === "function" ? next(current) : next;
      persistSubtitleStylePreference(resolved, preferenceStorage);
      return resolved;
    });
  };
  const updateSubtitleStyle = (next) => setSubtitleStyle((current) => ({ ...current, ...next }));
  const { resumeSeconds, saveProgress, clearProgress } = useVideoProgress(buildVideoKey(seriesId, videoId), preferenceStorage);
  useVideoVolume(previewVideoRef, previewSource, preferenceStorage);
  usePlayedRanges(previewVideoRef, buildVideoKey(seriesId,videoId), previewSource, preferenceStorage);
  const nativeFullscreen = useNativeFullscreenSubtitles({
    videoRef: previewVideoRef,
    subtitleTrackRef,
    videoSource: previewSource,
    subtitleSource: previewSubtitleSource,
    subtitlesEnabled,
    onSubtitlesEnabledChange: setSubtitlesEnabled,
  });
  const showSubtitleOverlay = Boolean(previewSubtitleSource) && subtitlesEnabled && !nativeFullscreen;
  const seekSeconds = previewSeekRequest ? previewSeekRequest.seconds : resumeSeconds;

  useEffect(() => {
    if (!Number.isFinite(seekSeconds) || !previewVideoRef.current) {
      return;
    }

    const video = previewVideoRef.current;
    const seekTo = () => {
      const duration = Number.isFinite(video.duration) ? video.duration : null;
      const nextSeconds =
        duration == null
          ? Math.max(0, seekSeconds)
          : Math.min(Math.max(0, seekSeconds), previewSeekRequest ? duration : Math.max(0, duration - 0.1));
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
  }, [previewSeekRequest, previewSource, seekSeconds]);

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
      <PlayerFrame videoRef={previewVideoRef} source={previewSource} storage={preferenceStorage}>
        <video
          key={previewSource}
          ref={previewVideoRef}
          className={`h-full w-full max-h-[72dvh] bg-black${showSubtitleOverlay ? " workspace-video-overlay-captions" : ""}`}
          slot="media"
          disablePictureInPicture
          preload="metadata"
          onTimeUpdate={(event) => {
            if (!event.currentTarget.ended) saveProgress(event.currentTarget.currentTime);
          }}
          onEnded={clearProgress}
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
        {showSubtitleOverlay ? (
          <WorkspaceSubtitleDisplay
            key={`subtitle-overlay:${previewSource}`}
            videoRef={previewVideoRef}
            subtitleTrackRef={subtitleTrackRef}
            subtitleSource={previewSubtitleSource}
            enabled={subtitlesEnabled}
            style={{ ...subtitleStyle, onPositionChange: (position) => updateSubtitleStyle({ position }) }}
          />
        ) : null}
      </PlayerFrame>
    </div>
  );
}
