from subprocess import CompletedProcess
from unittest.mock import patch

from backend.video_summary.infrastructure.runtime_capabilities import (
    _has_amd_display_adapter,
    _is_nvidia_cuda_available,
    detect_runtime_capabilities,
)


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
