import json
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.local.routes import local_import
from backend.video_summary.library.series_digest import Digest, bind_digest, episode_previews
from backend.video_summary.library.models import SeriesDigestSource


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
    records = [{"title": "实验", "video_id": key, "chapters": [{"title": "结果", "start_seconds": 24}]} for key in ("a", "b")]
    draft = Digest(kind="topic", intro="结果", insights=[{"text": "对比", "sources": [{"ref": 1}, {"ref": 2, "c": 1}]}])
    source = bind_digest(draft, records)["insights"][0]["sources"][1]
    assert source == {"video_id": "b", "start_seconds": 24, "chapter_title": "结果"}
    with pytest.raises(ValueError):
        bind_digest(draft, records[:1])


def test_long_course_groups_cover_each_video_once_in_order():
    rows = [{"video_id": str(i), "title": str(i)} for i in range(1, 38)]
    groups = [{"title": str(a), "summary": "阶段", "episodes": list(range(a, b))}
              for a, b in [(1, 14), (14, 29), (29, 38)]]
    draft = Digest(kind="course", intro="主线", groups=groups)
    bound = bind_digest(draft, rows)
    assert [v for g in bound["groups"] for v in g["episodes"]] == [r["video_id"] for r in rows]
    draft.groups[1].episodes[0] = 13
    with pytest.raises(ValueError):
        bind_digest(draft, rows)


def test_updated_episode_discards_obsolete_frame_picks_and_uses_real_frame_time():
    chapters = [dict(image_url=f"/{i}.jpg", start_seconds=i * 100, end_seconds=i * 100 + i,
                     image_timestamp_seconds=i * 100 + 0.25) for i in range(1, 4)]
    source = SeriesDigestSource(title="test", content="旧", versions={"v": 2}, saved_versions={"v": 1},
                                summaries=[dict(video_id="v", title="示例", chapters=chapters)],
                                payload={"key_chapters": {"v": [5]}}, stale=True)
    assert [i["start_seconds"] for i in episode_previews(source)[0]["images"]] == [200.25, 300.25]
