import { useEffect, useLayoutEffect, useState } from "react";

const AUDIO_STORAGE_KEY = "video-include.playback-audio";
const PROGRESS_STORAGE_PREFIX = "video-include.playback-progress:";

export function startVideoPlayback(video) {
  video.play().catch((error) => {
    if (error.name !== "NotAllowedError" && error.name !== "AbortError") {
      console.error("视频播放失败", error);
    }
  });
}

export function useVideoVolume(videoRef, videoSource, storage) {
  useLayoutEffect(() => {
    const video = videoRef.current;
    if (!video || !storage) return;

    let saved = null;
    try {
      saved = JSON.parse(storage.getItem(AUDIO_STORAGE_KEY));
    } catch {
      // A damaged value falls back to the browser defaults.
    }
    if (saved && typeof saved === "object") {
      if (Number.isFinite(saved.volume) && saved.volume >= 0 && saved.volume <= 1) video.volume = saved.volume;
      video.muted = saved.muted === true;
    }

    const saveVolume = () => {
      storage.setItem(AUDIO_STORAGE_KEY, JSON.stringify({
        volume: video.volume,
        muted: video.muted,
      }));
    };
    video.addEventListener("volumechange", saveVolume);
    return () => video.removeEventListener("volumechange", saveVolume);
  }, [videoRef, videoSource, storage]);
}

export function useVideoProgress(videoKey, storage) {
  const storageKey = videoKey ? PROGRESS_STORAGE_PREFIX + videoKey : null;
  const [resume, setResume] = useState(null);

  useEffect(() => {
    if (!storageKey || !storage) return;
    const seconds = Number(storage.getItem(storageKey));
    setResume({ storageKey, seconds: Number.isFinite(seconds) && seconds > 0 ? seconds : null });
  }, [storageKey, storage]);

  return {
    resumeSeconds: storageKey && resume?.storageKey === storageKey ? resume.seconds : null,
    saveProgress(seconds) {
      if (!storageKey || !storage || !Number.isFinite(seconds) || seconds < 1) return;
      const value = String(Math.floor(seconds));
      if (storage.getItem(storageKey) !== value) storage.setItem(storageKey, value);
    },
    clearProgress() {
      if (!storageKey || !storage) return;
      storage.removeItem(storageKey);
      setResume(null);
    },
  };
}
