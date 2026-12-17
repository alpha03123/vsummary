from concurrent.futures import ThreadPoolExecutor
from subprocess import CompletedProcess
from threading import Event
from unittest.mock import patch

import pytest

from backend.video_summary.infrastructure.runtime_capabilities import (
    _detect_runtime_capabilities,
    _has_amd_display_adapter,
    _is_nvidia_cuda_available,
    detect_runtime_capabilities,
)


@pytest.fixture(autouse=True)
def fresh_capabilities():
    _detect_runtime_capabilities.cache_clear()
    yield
    _detect_runtime_capabilities.cache_clear()


def test_concurrent_requests_share_one_hardware_probe():
    started = Event()
    release = Event()

    def probe():
        started.set()
        assert release.wait(5)
        return True

    with patch("backend.video_summary.infrastructure.runtime_capabilities._is_nvidia_cuda_available", side_effect=probe) as mocked:
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(detect_runtime_capabilities)
            assert started.wait(5)
            second = pool.submit(detect_runtime_capabilities)
            release.set()
            assert first.result() is second.result() is detect_runtime_capabilities()
        mocked.assert_called_once()


def test_nvidia_hardware_does_not_imply_onnx_cuda_support():
    with patch("backend.video_summary.infrastructure.runtime_capabilities._is_nvidia_cuda_available", return_value=True), \
        patch("backend.video_summary.infrastructure.runtime_capabilities.platform.system", return_value="Windows"), \
        patch("onnxruntime.get_available_providers", return_value=["CPUExecutionProvider"]):
        capabilities = detect_runtime_capabilities()
    assert capabilities.nvidia_cuda_available
    assert not capabilities.gpu_embedding_available
    assert capabilities.unavailable_reason


def test_nvidia_and_amd_probes_handle_none_stdout_and_use_replace_errors():
    none_result = CompletedProcess(args=["nvidia-smi"], returncode=0, stdout=None, stderr="")
    with patch("backend.video_summary.infrastructure.runtime_capabilities.subprocess.run", return_value=none_result) as mock_run:
        assert _is_nvidia_cuda_available() is False
        assert mock_run.call_args.kwargs.get("errors") == "replace"

    with patch("backend.video_summary.infrastructure.runtime_capabilities.subprocess.run", return_value=none_result) as mock_run:
        assert _has_amd_display_adapter() is False
        assert mock_run.call_args.kwargs.get("errors") == "replace"
