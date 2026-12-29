import { useEffect, useRef, useState } from "react";
import { MediaController, MediaControlBar, MediaPlayButton, MediaTimeRange, MediaTimeDisplay,
  MediaMuteButton, MediaVolumeRange, MediaPlaybackRateButton, MediaFullscreenButton } from "media-chrome/react";
import { ListVideo } from "lucide-react";
import "media-chrome/dist/lang/zh-CN.js";
import { setLanguage } from "media-chrome/dist/utils/i18n.js";

setLanguage("zh-CN");

export function PlayerFrame({ children, videoRef, source, storage, continuous }) {
  const [auto, setAuto] = useState(() => storage.getItem("continuous-play") !== "false");
  const [notice, setNotice] = useState("");
  const timer = useRef();
  useEffect(() => {
    const video = videoRef.current;
    const applyRate = () => {
      const rate = storage.getItem("playback-rate");
      if (rate) video.playbackRate = Number(rate);
    };
    const remember = () => {
      if (video.readyState) storage.setItem("playback-rate", String(video.playbackRate));
    };
    video.addEventListener("loadedmetadata", applyRate);
    if (video.readyState) applyRate();
    video.addEventListener("ratechange", remember);
    return () => {
      video.removeEventListener("loadedmetadata", applyRate);
      video.removeEventListener("ratechange", remember);
      clearTimeout(timer.current);
    };
  }, [videoRef, storage, source]);

  function seek(event) {
    if (!["ArrowLeft","ArrowRight"].includes(event.key) || event.altKey || event.metaKey || event.ctrlKey ||
        event.target.closest("input, textarea, [contenteditable], media-volume-range, media-time-range")) return;
    const video = videoRef.current;
    if (!Number.isFinite(video.duration)) return;
    event.preventDefault();
    event.stopPropagation();
    const forward = event.key === "ArrowRight";
    video.currentTime = Math.min(video.duration, Math.max(0, video.currentTime + (forward ? 10 : -10)));
    setNotice(forward ? "快进 10 秒" : "快退 10 秒");
    clearTimeout(timer.current);
    timer.current = setTimeout(() => setNotice(""), 900);
  }

  return <MediaController tabIndex={0} onKeyDownCapture={seek} autohide="2.6"
    className="workspace-video-frame relative overflow-hidden rounded-3xl border border-line bg-black shadow-sm">
    {children}
    {notice && <span slot="top-chrome" className="mx-auto mt-3 rounded-full bg-black/65 px-3 py-1 text-xs text-white">{notice}</span>}
    <MediaControlBar className="items-center">
      <MediaPlayButton />
      <MediaTimeRange />
      <MediaTimeDisplay showDuration />
      <MediaMuteButton />
      <MediaVolumeRange className="watch-volume" />
      <MediaPlaybackRateButton rates="1 1.25 1.5 2 3" />
      {continuous && <button type="button" title={auto ? "连续播放：已开启" : "连续播放：已关闭"} aria-label="连续播放" aria-pressed={auto}
        className="flex items-center self-stretch px-2 text-white transition-colors hover:bg-white/15 aria-[pressed=false]:text-white/50"
        onClick={() => { storage.setItem("continuous-play",String(!auto)); setAuto(!auto); }}>
        <ListVideo size={17} />
      </button>}
      <MediaFullscreenButton />
    </MediaControlBar>
  </MediaController>;
}
