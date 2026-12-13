import { useLayoutEffect, useRef, useState } from "react";

function isVideoFullscreen(video) {
  return document.fullscreenElement === video || video?.webkitDisplayingFullscreen === true;
}

export function useNativeFullscreenSubtitles({
  videoRef,
  subtitleTrackRef,
  videoSource,
  subtitleSource,
  subtitlesEnabled,
  onSubtitlesEnabledChange,
}) {
  const [nativeFullscreen, setNativeFullscreen] = useState(false);
  const enabledRef = useRef(subtitlesEnabled);
  const onChangeRef = useRef(onSubtitlesEnabledChange);

  enabledRef.current = subtitlesEnabled;
  onChangeRef.current = onSubtitlesEnabledChange;

  useLayoutEffect(() => {
    const video = videoRef.current;
    const track = subtitleTrackRef.current?.track;
    if (!video || !track) {
      setNativeFullscreen(false);
      return undefined;
    }

    const syncFullscreen = () => setNativeFullscreen(isVideoFullscreen(video));

    const handleTextTracksChange = () => {
      const showing = track.mode === "showing";
      if (showing !== enabledRef.current) {
        onChangeRef.current(showing);
      }
    };

    const textTracks = video.textTracks;
    document.addEventListener("fullscreenchange", syncFullscreen);
    video.addEventListener("webkitbeginfullscreen", syncFullscreen);
    video.addEventListener("webkitendfullscreen", syncFullscreen);
    textTracks?.addEventListener?.("change", handleTextTracksChange);
    track.mode = subtitlesEnabled ? "showing" : "disabled";
    syncFullscreen();

    return () => {
      document.removeEventListener("fullscreenchange", syncFullscreen);
      video.removeEventListener("webkitbeginfullscreen", syncFullscreen);
      video.removeEventListener("webkitendfullscreen", syncFullscreen);
      textTracks?.removeEventListener?.("change", handleTextTracksChange);
    };
  }, [videoSource, subtitleSource, subtitlesEnabled, subtitleTrackRef, videoRef]);

  return nativeFullscreen;
}
