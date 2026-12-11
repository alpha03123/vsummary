import { useEffect, useRef, useState } from "react";

function isVideoFullscreen(video) {
  return document.fullscreenElement === video || video?.webkitDisplayingFullscreen === true;
}

export function useNativeFullscreenSubtitles({
  videoRef,
  subtitleTrackRef,
  subtitleSource,
  subtitlesEnabled,
  onSubtitlesEnabledChange,
}) {
  const [nativeFullscreen, setNativeFullscreen] = useState(false);
  const expectedModeRef = useRef(null);
  const enabledRef = useRef(subtitlesEnabled);
  const onChangeRef = useRef(onSubtitlesEnabledChange);

  enabledRef.current = subtitlesEnabled;
  onChangeRef.current = onSubtitlesEnabledChange;

  useEffect(() => {
    const video = videoRef.current;
    const trackElement = subtitleTrackRef.current;
    if (!video || !subtitleSource) {
      expectedModeRef.current = null;
      setNativeFullscreen(false);
      return undefined;
    }

    const applyTrackMode = (fullscreen) => {
      const track = subtitleTrackRef.current?.track;
      if (!track) {
        return;
      }
      // Disabled keeps the native CC menu unchecked ("关闭") when subtitles are off.
      // Hidden loads cues for our custom overlay in windowed mode without double captions.
      // Showing delegates rendering to native fullscreen captions when enabled.
      const targetMode = !enabledRef.current
        ? "disabled"
        : fullscreen
          ? "showing"
          : "hidden";
      expectedModeRef.current = targetMode;
      if (track.mode !== targetMode) {
        track.mode = targetMode;
      }
    };

    const syncTrackMode = () => {
      const fullscreen = isVideoFullscreen(video);
      setNativeFullscreen(fullscreen);
      applyTrackMode(fullscreen);
    };

    // Sync toggles made through the browser's native `<video>` CC menu (both windowed and
    // fullscreen) back into React state so fullscreen transitions never resurrect closed captions.
    const handleTextTracksChange = () => {
      const track = subtitleTrackRef.current?.track;
      if (!track) {
        return;
      }
      if (track.mode === expectedModeRef.current) {
        return;
      }
      const fullscreen = isVideoFullscreen(video);
      if (track.mode === "disabled") {
        expectedModeRef.current = "disabled";
        if (enabledRef.current) {
          onChangeRef.current?.(false);
        }
        return;
      }
      if (track.mode === "showing") {
        if (!fullscreen) {
          expectedModeRef.current = "hidden";
          track.mode = "hidden";
        } else {
          expectedModeRef.current = "showing";
        }
        if (!enabledRef.current) {
          onChangeRef.current?.(true);
        }
      }
    };

    const textTracks = video.textTracks;
    document.addEventListener("fullscreenchange", syncTrackMode);
    video.addEventListener("webkitbeginfullscreen", syncTrackMode);
    video.addEventListener("webkitendfullscreen", syncTrackMode);
    video.addEventListener("loadedmetadata", syncTrackMode);
    trackElement?.addEventListener("load", syncTrackMode);
    textTracks?.addEventListener?.("change", handleTextTracksChange);
    syncTrackMode();

    return () => {
      document.removeEventListener("fullscreenchange", syncTrackMode);
      video.removeEventListener("webkitbeginfullscreen", syncTrackMode);
      video.removeEventListener("webkitendfullscreen", syncTrackMode);
      video.removeEventListener("loadedmetadata", syncTrackMode);
      trackElement?.removeEventListener("load", syncTrackMode);
      textTracks?.removeEventListener?.("change", handleTextTracksChange);
    };
  }, [subtitleSource, subtitlesEnabled, subtitleTrackRef, videoRef]);

  return nativeFullscreen;
}
