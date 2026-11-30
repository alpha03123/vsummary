from __future__ import annotations

import tempfile
from concurrent.futures import ThreadPoolExecutor
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from backend.video_summary.infrastructure.media_tools import FfmpegMediaProcessor
from backend.video_summary.infrastructure.visual_frame_pool import build_or_load_visual_frame_pool


class FakeFrameProcessor:
    def __init__(self, duration: float) -> None:
        self.duration = duration
        self.calls: list[float] = []

    def probe_duration(self, video_path: Path) -> float:
        return self.duration

    def extract_frame(self, video_path: Path, timestamp_seconds: float, output_path: Path) -> Path:
        self.calls.append(timestamp_seconds)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (64, 36), color=(int(timestamp_seconds * 10) % 255, 20, 30)).save(output_path)
        return output_path


class VisualFramePoolTests(unittest.TestCase):
    def test_caps_grid_images_and_reuses_manifest(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "video.mp4").write_bytes(b"video")
            processor = FakeFrameProcessor(duration=180)
            first = build_or_load_visual_frame_pool(
                video_path=root / "video.mp4",
                output_dir=root / "output",
                max_input_images=2,
                media_processor=processor,
            )
            calls_after_first = list(processor.calls)
            second = build_or_load_visual_frame_pool(
                video_path=root / "video.mp4",
                output_dir=root / "output",
                max_input_images=2,
                media_processor=processor,
            )

            self.assertEqual(2, len(first.image_paths))
            self.assertEqual(18, len(calls_after_first))
            self.assertEqual(calls_after_first, processor.calls)
            self.assertEqual(first.image_paths, second.image_paths)
            self.assertFalse((root / "output" / "visual_frame_pool" / "grid-2" / "raw").exists())

    def test_keeps_incomplete_tail_grid_for_short_videos(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "video.mp4").write_bytes(b"video")
            pool = build_or_load_visual_frame_pool(
                video_path=root / "video.mp4",
                output_dir=root / "output",
                max_input_images=10,
                media_processor=FakeFrameProcessor(duration=20),
            )

            self.assertEqual(3, len(pool.image_paths))
            self.assertEqual(2, len(pool.timestamps_by_image[-1]))
            self.assertFalse((root / "output" / "visual_frame_pool" / "grid-10" / "raw").exists())

    def test_serializes_concurrent_builds_for_the_same_pool(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "video.mp4").write_bytes(b"video")
            processor = FakeFrameProcessor(duration=20)

            def build_pool():
                return build_or_load_visual_frame_pool(
                    video_path=root / "video.mp4",
                    output_dir=root / "output",
                    max_input_images=2,
                    media_processor=processor,
                )

            with ThreadPoolExecutor(max_workers=2) as executor:
                first, second = list(executor.map(lambda _item: build_pool(), range(2)))

            self.assertEqual(first.image_paths, second.image_paths)
            self.assertTrue(all(path.is_file() for path in first.image_paths))
            self.assertFalse((root / "output" / "visual_frame_pool" / "grid-2" / "raw").exists())

    def test_native_ffmpeg_uses_single_streaming_keyframe_pass_and_scales_thumbnails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video_path = root / "video.mp4"
            video_path.write_bytes(b"video")
            commands: list[list[str]] = []

            def fake_run(command: list[str], **_kwargs):
                commands.append(command)
                out_pattern = Path(command[-1])
                raw_dir = out_pattern.parent
                pts_lines = []
                for idx in range(1, 13):
                    img_path = raw_dir / f"kf-{idx:05d}.jpg"
                    Image.new("RGB", (320, 180), color=(idx * 20 % 255, 40, 80)).save(img_path)
                    pts_lines.append(f"[Parsed_showinfo_2] n:{idx-1} pts:{idx*1000} pts_time:{idx * 10.0:.3f}")
                return 0, "\n".join(pts_lines)

            processor = FfmpegMediaProcessor()
            with (
                patch.object(FfmpegMediaProcessor, "probe_duration", return_value=120.0),
                patch("backend.video_summary.infrastructure.visual_frame_pool._cached_has_video_stream", return_value=True),
                patch("backend.video_summary.infrastructure.visual_frame_pool._run_streaming_ffmpeg", side_effect=fake_run),
                patch.object(FfmpegMediaProcessor, "extract_frame") as extract_frame,
            ):
                pool = build_or_load_visual_frame_pool(
                    video_path=video_path,
                    output_dir=root / "output",
                    max_input_images=2,
                    media_processor=processor,
                )

            self.assertEqual(1, len(commands))
            self.assertIn("-discard", commands[0])
            self.assertIn("nokey", commands[0])
            self.assertTrue(any("scale=320:180" in arg for arg in commands[0]))
            extract_frame.assert_not_called()
            self.assertEqual(2, len(pool.image_paths))
            self.assertEqual(12, sum(len(ts) for ts in pool.timestamps_by_image))
            self.assertFalse((root / "output" / "visual_frame_pool" / "grid-2" / "raw").exists())

    def test_native_ffmpeg_falls_back_to_uniform_stream_when_short_video_has_sparse_keyframes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            video_path = root / "short.mp4"
            video_path.write_bytes(b"video")
            commands: list[list[str]] = []

            def fake_run(command: list[str], **_kwargs):
                commands.append(command)
                out_pattern = Path(command[-1])
                raw_dir = out_pattern.parent
                if "-discard" in command:
                    # Only 2 keyframes -> too sparse, should fall back to uniform streaming pass.
                    for idx in range(1, 3):
                        Image.new("RGB", (320, 180), color=(idx * 40, 10, 10)).save(raw_dir / f"kf-{idx:05d}.jpg")
                    return 0, "pts_time:0.0\npts_time:60.0"
                for idx in range(1, 11):
                    Image.new("RGB", (320, 180), color=(idx * 25 % 255, 60, 120)).save(raw_dir / f"uf-{idx:05d}.jpg")
                return 0, ""

            processor = FfmpegMediaProcessor()
            with (
                patch.object(FfmpegMediaProcessor, "probe_duration", return_value=112.0),
                patch("backend.video_summary.infrastructure.visual_frame_pool._cached_has_video_stream", return_value=True),
                patch("backend.video_summary.infrastructure.visual_frame_pool._run_streaming_ffmpeg", side_effect=fake_run),
                patch.object(FfmpegMediaProcessor, "extract_frame") as extract_frame,
            ):
                pool = build_or_load_visual_frame_pool(
                    video_path=video_path,
                    output_dir=root / "output",
                    max_input_images=2,
                    media_processor=processor,
                )

            self.assertEqual(2, len(commands))
            self.assertIn("-discard", commands[0])
            self.assertTrue(any("fps=1/" in arg for arg in commands[1]))
            extract_frame.assert_not_called()
            self.assertEqual(2, len(pool.image_paths))
            self.assertEqual(10, sum(len(ts) for ts in pool.timestamps_by_image))


if __name__ == "__main__":
    unittest.main()
