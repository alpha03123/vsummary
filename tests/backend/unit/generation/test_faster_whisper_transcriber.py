from __future__ import annotations

import sys
import types
import unittest
import wave
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np
from faster_whisper.transcribe import Segment, TranscriptionInfo, TranscriptionOptions
from faster_whisper.vad import VadOptions

from backend.video_summary.infrastructure.asr.faster_whisper_transcriber import (
    FasterWhisperTranscriber,
    _discover_nvidia_bin_dirs,
)
from tests._api_fixtures import mock_service


class FasterWhisperTranscriberTests(unittest.TestCase):
    def setUp(self) -> None:
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.audio_path = directory / "audio.wav"
        self.output_stem = directory / "transcript"
        self._write_audio()

    def _write_audio(self, *, rate: int = 16000, channels: int = 1, width: int = 2) -> None:
        with wave.open(str(self.audio_path), "wb") as audio:
            audio.setparams((channels, width, rate, 0, "NONE", "not compressed"))
            audio.writeframes(np.array([-32768, -16384, 0, 32767], dtype=np.int16).tobytes())

    def test_passes_normalized_mono_samples_directly_to_whisper(self) -> None:
        transcriber = self._build_transcriber()
        with patch.object(
            transcriber._model,
            "transcribe",
            return_value=(iter([_segment("Hello")]), _transcription_info(duration=2.0, language="en")),
        ) as transcribe:
            progress = []
            transcriber.transcribe(self.audio_path, self.output_stem, progress.append)

        audio = transcribe.call_args.args[0]
        self.assertEqual(audio.dtype, np.float32)
        np.testing.assert_array_equal(audio, [-1.0, -0.5, 0.0, 32767 / 32768])
        self.assertTrue(transcribe.call_args.kwargs["vad_filter"])
        self.assertEqual(progress, [0.5])

    def test_rejects_incompatible_or_truncated_audio_before_inference(self) -> None:
        transcriber = self._build_transcriber()
        for options in ({"rate": 8000}, {"channels": 2}, {"width": 1}):
            with self.subTest(options=options):
                self._write_audio(**options)
                with self.assertRaises(ValueError):
                    transcriber.transcribe(self.audio_path, self.output_stem)

        self._write_audio()
        self.audio_path.write_bytes(self.audio_path.read_bytes()[:-2])
        with self.assertRaises(ValueError):
            transcriber.transcribe(self.audio_path, self.output_stem)

    def test_cpu_transcriber_does_not_require_nvidia_packages(self) -> None:
        fake_module = types.ModuleType("faster_whisper")
        fake_module.WhisperModel = FakeWhisperModel
        previous_module = sys.modules.get("faster_whisper")
        sys.modules["faster_whisper"] = fake_module
        try:
            with patch(
                "backend.video_summary.infrastructure.asr.faster_whisper_transcriber._ensure_windows_cuda_dll_dirs",
                side_effect=AssertionError("CPU mode must not scan CUDA DLL dirs"),
            ):
                transcriber = FasterWhisperTranscriber(
                    "model-dir",
                    device="cpu",
                    compute_type="int8",
                    transcription_mode="fast",
                )
        finally:
            if previous_module is None:
                sys.modules.pop("faster_whisper", None)
            else:
                sys.modules["faster_whisper"] = previous_module

        self.assertIsInstance(transcriber, FasterWhisperTranscriber)

    def test_missing_nvidia_namespace_is_ignored_when_discovering_cuda_dlls(self) -> None:
        with patch(
            "backend.video_summary.infrastructure.asr.faster_whisper_transcriber.importlib.util.find_spec",
            side_effect=ModuleNotFoundError("No module named 'nvidia'"),
        ):
            self.assertEqual(_discover_nvidia_bin_dirs(), [])

    def test_transcriber_passes_initial_prompt_to_faster_whisper(self) -> None:
        fake_module = types.ModuleType("faster_whisper")
        fake_module.WhisperModel = FakeWhisperModel
        previous_module = sys.modules.get("faster_whisper")
        sys.modules["faster_whisper"] = fake_module
        try:
            transcriber = FasterWhisperTranscriber(
                "model-dir",
                device="cpu",
                compute_type="int8",
                transcription_mode="fast",
                initial_prompt="以下为简体中文普通话转写文本。",
            )
            with patch.object(
                transcriber._model,
                "transcribe",
                return_value=(iter([]), _transcription_info(duration=0, language="zh")),
            ) as transcribe:
                transcriber.transcribe(self.audio_path, self.output_stem)
        finally:
            if previous_module is None:
                sys.modules.pop("faster_whisper", None)
            else:
                sys.modules["faster_whisper"] = previous_module

        self.assertEqual(transcribe.call_args.kwargs["initial_prompt"], "以下为简体中文普通话转写文本。")
        self.assertIn("以下为简体中文普通话转写文本。", transcriber.cache_identity)

    def test_auto_language_simplifies_chinese_transcript(self) -> None:
        transcriber = self._build_transcriber()
        with patch.object(
            transcriber._model,
            "transcribe",
            return_value=(
                iter([_segment("繁體中文")]),
                _transcription_info(duration=1.0, language="zh"),
            ),
        ) as transcribe, patch(
            "backend.video_summary.infrastructure.asr.faster_whisper_transcriber._load_chinese_simplifier",
            return_value=lambda text: text.replace("繁體", "繁体"),
        ) as simplify_chinese:
            transcript = transcriber.transcribe(self.audio_path, self.output_stem)

        self.assertEqual(transcribe.call_args.kwargs["language"], None)
        self.assertEqual(transcript.language, "zh")
        self.assertEqual(transcript.full_text, "繁体中文")
        simplify_chinese.assert_called_once_with()

    def test_auto_language_does_not_normalize_english_transcript(self) -> None:
        transcriber = self._build_transcriber()
        with patch.object(
            transcriber._model,
            "transcribe",
            return_value=(
                iter([_segment("English transcript")]),
                _transcription_info(duration=1.0, language="en"),
            ),
        ) as transcribe, patch(
            "backend.video_summary.infrastructure.asr.faster_whisper_transcriber._load_chinese_simplifier",
            side_effect=AssertionError("English transcript must not use OpenCC"),
        ):
            transcript = transcriber.transcribe(self.audio_path, self.output_stem)

        self.assertEqual(transcribe.call_args.kwargs["language"], None)
        self.assertEqual(transcript.language, "en")
        self.assertEqual(transcript.full_text, "English transcript")

    def _build_transcriber(self) -> FasterWhisperTranscriber:
        fake_module = types.ModuleType("faster_whisper")
        fake_module.WhisperModel = FakeWhisperModel
        previous_module = sys.modules.get("faster_whisper")
        sys.modules["faster_whisper"] = fake_module
        self.addCleanup(_restore_module, "faster_whisper", previous_module)
        return FasterWhisperTranscriber(
            "model-dir",
            device="cpu",
            compute_type="int8",
            transcription_mode="fast",
        )


class FakeWhisperModel:
    feature_extractor = types.SimpleNamespace(sampling_rate=16000)

    def __init__(self, model_size: str, *, device: str, compute_type: str) -> None:
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type

    def transcribe(self, audio: np.ndarray, **kwargs):
        del audio, kwargs
        raise AssertionError("transcribe must be patched in this test")


def _restore_module(name: str, previous_module: types.ModuleType | None) -> None:
    if previous_module is None:
        sys.modules.pop(name, None)
    else:
        sys.modules[name] = previous_module


def _segment(text: str) -> Segment:
    return Segment(id=0, seek=0, start=0.0, end=1.0, text=text, tokens=[], avg_logprob=0.0,
                   compression_ratio=1.0, no_speech_prob=0.0, words=None, temperature=0.0)


def _transcription_info(*, duration: float, language: str) -> TranscriptionInfo:
    return TranscriptionInfo(language=language, language_probability=1.0, duration=duration,
                             duration_after_vad=duration, all_language_probs=None,
                             transcription_options=mock_service(TranscriptionOptions), vad_options=VadOptions())
