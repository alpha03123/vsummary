import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.local.routes import local_import
from backend.video_summary.infrastructure.llm.series_digest import resolve_digest_links


def test_stream_reports_completed_files_and_distinguishes_failure_from_success():
    app = FastAPI()

    @app.post("/batch")
    def batch(fail: bool = False):
        def run(progress):
            progress(0, 2, "第一集.mp4")
            progress(1, 2, "第二集.mp4")
            if fail:
                raise ValueError("无效媒体")
            return {"count": 2}
        return local_import._import_response(run, True)

    with TestClient(app) as client:
        for fail in (False, True):
            response = client.post("/batch", params={"fail": fail})
            events = [json.loads(line) for line in response.iter_lines()]
            assert [event["done"] for event in events[:-1]] == [0, 1]
            assert events[-1] == ({"error": "无效媒体"} if fail else {"result": {"count": 2}})


def test_folder_import_keeps_supported_files_and_checks_all_volumes(tmp_path, monkeypatch):
    nested = tmp_path / "章节"
    nested.mkdir()
    for file in [tmp_path / "1.MP4", nested / "2.wav", nested / "说明.txt"]:
        file.touch()
    monkeypatch.setattr(local_import, "select_local_media_directory", lambda: str(tmp_path))
    workspace = SimpleNamespace(can_hardlink=lambda p: p.parent == tmp_path)
    result = local_import.select_local_media(SimpleNamespace(linked_series_workspace=workspace), folder=True)
    assert set(result["source_paths"]) == {str(tmp_path / "1.MP4"), str(nested / "2.wav")}
    assert result["incompatible_source_names"] == ["2.wav"]
    assert not result["hardlink_available"]


def test_digest_references_use_identity_even_for_duplicate_titles():
    records = [{"title": "实验", "video_id": key} for key in ("a", "b")]
    assert resolve_digest_links("[实验](#ref-2)", records) == "[实验](#video-b)"
    with pytest.raises(ValueError):
        resolve_digest_links("[实验](#ref-0)", records)
