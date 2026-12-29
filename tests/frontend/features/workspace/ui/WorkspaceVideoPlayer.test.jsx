import { WorkspaceVideoPlayer } from "@workspace/workspace/ui/WorkspaceVideoPlayer";
import { render } from "@src/testing/renderWorkspace";
import { cleanup, fireEvent } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

let pauseSpy;

beforeEach(() => {
  pauseSpy = vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(() => {});
});

afterEach(() => {
  cleanup();
  pauseSpy.mockRestore();
});

describe("WorkspaceVideoPlayer", () => {
  it("seeks the <video> and calls play() when playerSeekRequest arrives", () => {
    const playMock = vi.fn(() => Promise.resolve());
    const playSpy = vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(playMock);

    try {
      const { rerender, container } = render(
        <WorkspaceVideoPlayer videoSource="/api/videos/s1/v1/preview" playerSeekRequest={null} />,
      );
      const video = container.querySelector("video");
      // jsdom: readyState is 0 by default; the effect attaches a one-time 'loadedmetadata' listener.
      expect(video).toBeInTheDocument();

      rerender(
        <WorkspaceVideoPlayer
          videoSource="/api/videos/s1/v1/preview"
          playerSeekRequest={{
            seconds: 12.5,
            endSeconds: 18,
            query: "",
            matchedText: "",
            chapterTitle: "Chapter 1",
            requestId: "1",
          }}
        />,
      );

      // Simulate metadata loaded → triggers the seek handler.
      Object.defineProperty(video, "readyState", { value: 1, configurable: true });
      Object.defineProperty(video, "duration", { value: 60, configurable: true });
      fireEvent.loadedMetadata(video);

      expect(video.currentTime).toBe(12.5);
      expect(playMock).toHaveBeenCalled();
    } finally {
      playSpy.mockRestore();
    }
  });

  it("clamps the seek to the video duration", () => {
    const playMock = vi.fn(() => Promise.resolve());
    const playSpy = vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(playMock);

    try {
      const { rerender, container } = render(
        <WorkspaceVideoPlayer videoSource="/api/videos/s1/v1/preview" playerSeekRequest={null} />,
      );
      const video = container.querySelector("video");
      Object.defineProperty(video, "readyState", { value: 1, configurable: true });
      Object.defineProperty(video, "duration", { value: 30, configurable: true });
      fireEvent.loadedMetadata(video);

      rerender(
        <WorkspaceVideoPlayer
          videoSource="/api/videos/s1/v1/preview"
          playerSeekRequest={{ seconds: 999, endSeconds: null, query: "", matchedText: "", chapterTitle: "", requestId: "2" }}
        />,
      );

      fireEvent.loadedMetadata(video);
      expect(video.currentTime).toBe(30);
    } finally {
      playSpy.mockRestore();
    }
  });

  it("restores the saved position only once for the current video source", () => {
    const play = vi.spyOn(HTMLMediaElement.prototype, "play").mockResolvedValue();
    try {
      const { rerender, container } = render(
        <WorkspaceVideoPlayer videoSource="/api/videos/s1/v1/preview" resumeSeconds={12} />,
      );
      const video = container.querySelector("video");
      Object.defineProperty(video, "readyState", { value: 1, configurable: true });
      Object.defineProperty(video, "duration", { value: 60, configurable: true });
      fireEvent.loadedMetadata(video);

      rerender(<WorkspaceVideoPlayer videoSource="/api/videos/s1/v1/preview" resumeSeconds={12} />);
      expect(video.currentTime).toBe(12);

      rerender(<WorkspaceVideoPlayer videoSource="/api/videos/s1/v1/preview" resumeSeconds={24} />);
      expect(video.currentTime).toBe(12);
      expect(play).not.toHaveBeenCalled();
    } finally {
      play.mockRestore();
    }
  });

  it("pauses the media when the preview panel unmounts", () => {
    const { unmount } = render(<WorkspaceVideoPlayer videoSource="/api/videos/s1/v1/preview" />);

    unmount();

    expect(pauseSpy).toHaveBeenCalledTimes(1);
  });

  it("keeps captions on screen when the player controls auto-hide", () => {
    const { container } = render(
      <WorkspaceVideoPlayer videoSource="/api/videos/s1/v1/preview" subtitleSource="/captions.vtt" />,
    );
    // media-chrome fades every child without this attribute together with the control bar.
    expect(container.querySelector("media-controller > [noautohide]")).toBeInTheDocument();
  });

  it("keeps the native track selected in windowed mode and carries native CC changes through fullscreen", () => {
    const track = new EventTarget();
    track.mode = "disabled";
    const tracks = Object.assign(new EventTarget(), {length: 1, 0: track, [Symbol.iterator]: Array.prototype.values});
    Object.defineProperty(HTMLTrackElement.prototype, "track", { value: track, configurable: true });
    const tracksGetter = vi.spyOn(HTMLMediaElement.prototype, "textTracks", "get").mockReturnValue(tracks);
    const onSubtitlesEnabledChange = vi.fn();
    const props = {
      videoSource: "/api/videos/s1/v1/preview",
      subtitleSource: "/api/videos/s1/v1/subtitles.vtt",
      onSubtitlesEnabledChange,
    };

    try {
      const { container, rerender } = render(<WorkspaceVideoPlayer {...props} subtitlesEnabled />);
      const video = container.querySelector("video");
      expect(track.mode).toBe("showing");

      track.mode = "disabled";
      tracks.dispatchEvent(new Event("change"));
      expect(onSubtitlesEnabledChange).toHaveBeenCalledExactlyOnceWith(false);
      rerender(<WorkspaceVideoPlayer {...props} subtitlesEnabled={false} />);

      Object.defineProperty(document, "fullscreenElement", { value: video, configurable: true });
      fireEvent(document, new Event("fullscreenchange"));
      expect(track.mode).toBe("disabled");

      track.mode = "showing";
      tracks.dispatchEvent(new Event("change"));
      expect(onSubtitlesEnabledChange).toHaveBeenLastCalledWith(true);
      rerender(<WorkspaceVideoPlayer {...props} subtitlesEnabled />);
      Object.defineProperty(document, "fullscreenElement", { value: null, configurable: true });
      fireEvent(document, new Event("fullscreenchange"));
      expect(track.mode).toBe("showing");
    } finally {
      delete document.fullscreenElement;
      delete HTMLTrackElement.prototype.track;
      tracksGetter.mockRestore();
    }
  });
});
