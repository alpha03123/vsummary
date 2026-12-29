from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import pytest

from backend.video_summary.infrastructure.config.settings import load_settings
from backend.video_summary.infrastructure.video_summary_runtime import AsrModelNotReadyError, build_video_summary_runtime


def test_missing_faster_whisper_model_is_deferred_until_asr_is_needed(tmp_path: Path) -> None:
    settings = load_settings(Path("config/settings.toml.example"), tmp_path)
    settings = replace(
        settings,
        asr=replace(settings.asr, provider="faster_whisper", language="auto", faster_whisper=replace(
            settings.asr.faster_whisper, models_dir=tmp_path / "models", model_size="small",
            device="cpu", compute_type="int8", transcription_mode="fast", initial_prompt="",
        )),
        openai=replace(settings.openai, provider="openai", model="test", base_url="http://127.0.0.1:1", api_key="test"),
        agent_context=replace(settings.agent_context, reasoning_effort="none", window_tokens=8192, reserved_output_tokens=512, direct_summary_threshold_ratio=0.9),
        generation=replace(settings.generation, summary_chunk_concurrency=1),
    )

    runtime = build_video_summary_runtime(settings)

    with pytest.raises(AsrModelNotReadyError, match="尚未下载"):
        runtime.transcriber.transcribe(tmp_path / "audio.wav", tmp_path / "transcript")


def test_llm_change_reuses_whisper_without_freezing_decode_settings(tmp_path: Path) -> None:
    settings = load_settings(Path("config/settings.toml.example"), tmp_path)
    model = tmp_path / "small"
    model.mkdir()
    (model / "model.bin").touch()
    (model / "config.json").touch()
    whisper = replace(settings.asr.faster_whisper, models_dir=tmp_path, model_size="small",
                      device="cpu", compute_type="int8", transcription_mode="fast", initial_prompt="")
    settings = replace(
        settings,
        asr=replace(settings.asr, provider="faster_whisper", language="auto", faster_whisper=whisper),
        openai=replace(settings.openai, provider="openai", model="first", api_key="test"),
    )
    with patch("faster_whisper.WhisperModel") as load:
        first = build_video_summary_runtime(settings)
        changed = replace(settings, openai=replace(settings.openai, model="second", api_key="new"))
        second = build_video_summary_runtime(changed)
        assert second.gateway is not first.gateway
        assert second.transcriber._model is first.transcriber._model

        decoding = replace(settings.asr, language="zh", faster_whisper=replace(whisper, initial_prompt="术语"))
        third = build_video_summary_runtime(replace(changed, asr=decoding))
        assert third.transcriber._model is first.transcriber._model
        assert third.transcriber.cache_identity != first.transcriber.cache_identity
        assert third.transcriber._decode_options["initial_prompt"] == "术语"
        assert "initial_prompt" not in first.transcriber._decode_options
        load.assert_called_once_with(str(model), device="cpu", compute_type="int8")
        precision = replace(settings.asr, faster_whisper=replace(whisper, compute_type="float32"))
        build_video_summary_runtime(replace(changed, asr=precision))
        assert load.call_count == 2
        load.assert_called_with(str(model), device="cpu", compute_type="float32")


def test_build_video_summary_runtime_forwards_summary_temperature(tmp_path: Path) -> None:
    settings = load_settings(Path("config/settings.toml.example"), tmp_path)
    settings = replace(
        settings,
        asr=replace(settings.asr, provider="faster_whisper", language="auto", faster_whisper=replace(
            settings.asr.faster_whisper, models_dir=tmp_path / "models", model_size="small",
            device="cpu", compute_type="int8", transcription_mode="fast", initial_prompt="",
        )),
        openai=replace(settings.openai, provider="openai", model="test", base_url="http://127.0.0.1:1", api_key="test"),
        generation=replace(settings.generation, summary_temperature=0.35),
    )

    runtime = build_video_summary_runtime(settings)

    assert runtime.summarizer._summary_temperature == 0.35
