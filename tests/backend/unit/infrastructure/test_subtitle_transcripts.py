from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from backend.video_summary.generation.cancellation import GenerationCancellationContext
from backend.video_summary.domain.models import Transcript, TranscriptSegment
from backend.video_summary.infrastructure.subtitle_transcripts import SubtitleTranscriptProvider


_SRT = """1
00:00:00,000 --> 00:00:01,500
简体中文字幕

"""


def test_bilibili_ai_zh_subtitle_is_selected(monkeypatch, tmp_path: Path) -> None:
    class FakeYoutubeDL:
        def __init__(self, options: dict[str, object]) -> None:
            assert options["listsubtitles"] is True

        def __enter__(self) -> "FakeYoutubeDL":
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_info(self, url: str, download: bool) -> dict[str, object]:
            assert url == "https://www.bilibili.com/video/BV1vJ3P6KEkh?p=2"
            return {
                "subtitles": {
                    "ai-en": [{"ext": "srt", "data": _SRT.replace("简体中文", "English")}],
                    "ai-zh": [{"ext": "srt", "data": _SRT}],
                }
            }

    monkeypatch.setattr("yt_dlp.YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(
        "backend.video_summary.infrastructure.subtitle_transcripts._load_embedded_subtitle",
        lambda video_path, output_path, cancellation=None: None,
    )
    transcript = SubtitleTranscriptProvider().load(
        tmp_path / "source.mp4", tmp_path,
        source_url="https://www.bilibili.com/video/BV1vJ3P6KEkh?p=2",
    )

    assert transcript is not None
    assert transcript.language == "zh"
    assert transcript.full_text == "简体中文字幕"


def test_bilibili_non_chinese_subtitles_are_rejected(monkeypatch, tmp_path: Path) -> None:
    class FakeYoutubeDL:
        def __init__(self, options: dict[str, object]) -> None:
            pass

        def __enter__(self) -> "FakeYoutubeDL":
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_info(self, url: str, download: bool) -> dict[str, object]:
            return {"subtitles": {"ai-en": [{"ext": "srt", "data": _SRT}]}}

    monkeypatch.setattr("yt_dlp.YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(
        "backend.video_summary.infrastructure.subtitle_transcripts._load_embedded_subtitle",
        lambda video_path, output_path, cancellation=None: None,
    )
    transcript = SubtitleTranscriptProvider().load(
        tmp_path / "source.mp4", tmp_path,
        source_url="https://www.bilibili.com/video/BV1NoTk6SERz",
    )

    assert transcript is None


@pytest.mark.parametrize("direct_fails", [True, False])
def test_bilibili_fallback_only_runs_when_direct_read_fails(monkeypatch, tmp_path: Path, direct_fails: bool) -> None:
    class FakeYoutubeDL:
        def __init__(self, options: dict[str, object]) -> None:
            pass

        def __enter__(self) -> "FakeYoutubeDL":
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_info(self, url: str, download: bool) -> dict[str, object]:
            if direct_fails:
                raise RuntimeError("HTTP Error 412: Precondition Failed")
            return {"subtitles": {}}

    class Fallback:
        def __init__(self) -> None:
            self.urls: list[str] = []

        def load(self, source_url: str) -> Transcript:
            self.urls.append(source_url)
            return Transcript(language="zh", segments=[TranscriptSegment(0, 1.5, "备用字幕")])

    monkeypatch.setattr("yt_dlp.YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(
        "backend.video_summary.infrastructure.subtitle_transcripts._load_embedded_subtitle",
        lambda video_path, output_path, cancellation=None: None,
    )
    fallback = Fallback()
    url = "https://www.bilibili.com/video/BV1vJ3P6KEkh?p=2"
    transcript = SubtitleTranscriptProvider(fallback).load(tmp_path / "source.mp4", tmp_path, source_url=url)

    assert fallback.urls == ([url] if direct_fails else [])
    assert (transcript.full_text if transcript else None) == ("备用字幕" if direct_fails else None)


def test_bilibili_primary_provider_skips_direct_ytdlp_probe(monkeypatch, tmp_path: Path) -> None:
    class UnexpectedYoutubeDL:
        def __init__(self, options: dict[str, object]) -> None:
            raise AssertionError("prefer_over_direct=True 时不应调用 yt-dlp 直连 B 站")

    class PrimaryProvider:
        prefer_over_direct = True

        def __init__(self) -> None:
            self.urls: list[str] = []

        def load(self, source_url: str) -> Transcript:
            self.urls.append(source_url)
            return Transcript(language="zh", segments=[TranscriptSegment(0, 1.5, "TikHub 字幕")])

    monkeypatch.setattr("yt_dlp.YoutubeDL", UnexpectedYoutubeDL)
    monkeypatch.setattr(
        "backend.video_summary.infrastructure.subtitle_transcripts._load_embedded_subtitle",
        lambda video_path, output_path, cancellation=None: None,
    )
    provider = PrimaryProvider()
    url = "https://www.bilibili.com/video/BV1vJ3P6KEkh?p=2"
    transcript = SubtitleTranscriptProvider(provider).load(tmp_path / "source.mp4", tmp_path, source_url=url)

    assert provider.urls == [url]
    assert transcript is not None and transcript.full_text == "TikHub 字幕"


@pytest.mark.parametrize("manual, expected", [
    ({"en": [{"ext": "srt", "url": "https://yt/en"}], "zh-TW": [{"ext": "vtt", "url": "https://yt/tw.vtt"}, {"ext": "srt", "url": "https://yt/tw"}]}, "繁體字幕"),
    ({"en": [{"ext": "srt", "url": "https://yt/en"}]}, None),
])
def test_youtube_reads_uploaded_chinese_subtitles_only(monkeypatch, tmp_path: Path, manual, expected) -> None:
    class Response:
        def __init__(self, body: str) -> None:
            self.body = body

        def read(self) -> bytes:
            return self.body.encode("utf-8")

    class FakeYoutubeDL:
        def __init__(self, options: dict[str, object]) -> None:
            pass

        def __enter__(self) -> "FakeYoutubeDL":
            return self

        def __exit__(self, *args: object) -> None:
            pass

        def extract_info(self, url: str, download: bool) -> dict[str, object]:
            assert url == "https://www.youtube.com/watch?v=abcdefghijk" and download is False
            # Auto captions (machine translated) carry Chinese too but must be ignored.
            return {"subtitles": manual, "automatic_captions": {"zh-Hans": [{"ext": "srt", "url": "https://yt/auto"}]}}

        def urlopen(self, url: str) -> Response:
            assert url == "https://yt/tw"
            return Response(_SRT.replace("简体中文", "繁體"))

    monkeypatch.setattr("yt_dlp.YoutubeDL", FakeYoutubeDL)
    monkeypatch.setattr(
        "backend.video_summary.infrastructure.subtitle_transcripts._load_embedded_subtitle",
        lambda video_path, output_path, cancellation=None: None,
    )
    transcript = SubtitleTranscriptProvider().load(
        tmp_path / "source.mp4", tmp_path, source_url="https://www.youtube.com/watch?v=abcdefghijk")
    assert (transcript.full_text if transcript else None) == expected


def test_embedded_chinese_text_subtitle_is_exported(monkeypatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake_run(command: list[str], cancellation=None) -> subprocess.CompletedProcess[str]:
        calls.append(command)
        if command[0] == "ffprobe":
            return subprocess.CompletedProcess(
                command,
                0,
                '{"streams":[{"index":2,"codec_type":"subtitle","codec_name":"mov_text","tags":{"language":"zh-Hans"}}]}',
                "",
            )
        Path(command[-1]).write_text(_SRT, encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr("backend.video_summary.infrastructure.subtitle_transcripts._run_subprocess", fake_run)
    transcript = SubtitleTranscriptProvider().load(tmp_path / "local.mp4", tmp_path)

    assert transcript is not None
    assert transcript.full_text == "简体中文字幕"
    assert calls[1][calls[1].index("-map") + 1] == "0:2"


def test_embedded_non_chinese_subtitle_is_rejected(monkeypatch, tmp_path: Path) -> None:
    def fake_run(command: list[str], cancellation=None) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            command,
            0,
            '{"streams":[{"index":2,"codec_type":"subtitle","codec_name":"mov_text","tags":{"language":"en"}}]}',
            "",
        )

    monkeypatch.setattr("backend.video_summary.infrastructure.subtitle_transcripts._run_subprocess", fake_run)
    assert SubtitleTranscriptProvider().load(tmp_path / "local.mp4", tmp_path) is None


def test_embedded_subtitle_subprocess_is_cancelled(monkeypatch) -> None:
    class FakeProcess:
        def __init__(self) -> None:
            self.returncode = -9
            self.killed = False

        def kill(self) -> None:
            self.killed = True

        def communicate(self) -> tuple[str, str]:
            cancellation.request_cancel()
            return "", ""

    cancellation = GenerationCancellationContext("subtitle-test")
    process = FakeProcess()

    monkeypatch.setattr(
        "backend.video_summary.infrastructure.subtitle_transcripts.subprocess.Popen",
        lambda *args, **kwargs: process,
    )

    from backend.video_summary.infrastructure.subtitle_transcripts import _run_subprocess

    with pytest.raises(InterruptedError):
        _run_subprocess(["ffprobe", "-version"], cancellation)

    assert process.killed is True
