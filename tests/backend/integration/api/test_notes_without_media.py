from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from backend.video_summary.library.usecases import ListVideoLibrary
from backend.local.http.app import create_app
from backend.video_summary.library.usecases import GetVideoNotes, CreateVideoNote, UpdateVideoNote, DeleteVideoNote, GetVideoSource
from tests._api_fixtures import make_api_container, make_workspace_services


def test_note_crud_without_source_media(stored_video):
    workspace, series_id, video_id = stored_video
    workspace.get_video_source(series_id,video_id).source_path.unlink()
    assert workspace.get_video_source(series_id,video_id) is None
    services = make_workspace_services(workspace_id=workspace.workspace_id,
        get_video_source=GetVideoSource(workspace), get_video_notes=GetVideoNotes(workspace),
        create_video_note=CreateVideoNote(workspace), update_video_note=UpdateVideoNote(workspace),
        delete_video_note=DeleteVideoNote(workspace))
    client = TestClient(create_app(make_api_container(services=services)))
    url = f"/api/videos/{series_id}/{video_id}/notes"
    created = client.post(url,json={"title":"Note","content":"Original","source":"manual"})
    assert created.status_code == 200
    note_id = created.json()["id"]
    updated = client.put(f"{url}/{note_id}",json={"expected_version":created.json()["row_version"],"title":"Updated","content":"New content [[IMG:1]]"})
    assert updated.status_code == 200
    assert updated.json()["content"] == "New content [[IMG:1]]"
    assert "找不到原视频" in updated.json()["frame_warning"]
    assert client.get(url).json()["notes"][0]["content"] == "New content [[IMG:1]]"
    assert client.delete(f"{url}/{note_id}").status_code == 200
    assert client.get(url).json()["notes"] == []
    assert client.put(f"{url}/{note_id}",json={"expected_version":updated.json()["row_version"],"title":"Missing","content":"Cannot revive"}).status_code == 404


def test_manual_frames_are_reused_across_edits_and_summary_refresh(stored_video, monkeypatch):
    from backend.video_summary.infrastructure.media_tools import FfmpegMediaProcessor
    from backend.video_summary.infrastructure.rag.agent_memory.retrieval import _build_notes_documents

    workspace, series_id, video_id = stored_video
    calls = []

    def extract(self, path, seconds, target):
        calls.append(seconds)
        target.write_bytes(f"frame {seconds}".encode())

    monkeypatch.setattr(FfmpegMediaProcessor, "probe_duration", lambda self, path: 300)
    monkeypatch.setattr(FfmpegMediaProcessor, "extract_frame", extract)
    services = make_workspace_services(
        workspace_id=workspace.workspace_id, linked_series_workspace=workspace,
        list_video_library=ListVideoLibrary(workspace), get_video_notes=GetVideoNotes(workspace),
        create_video_note=CreateVideoNote(workspace), update_video_note=UpdateVideoNote(workspace),
    )
    client = TestClient(create_app(make_api_container(services=services)))
    base = f"/api/videos/{series_id}/{video_id}"
    content = "窗边 [[TIME:01:02.125]] [[IMG:01:02.125]] [[IMG:62.125]]"
    created = client.post(base + "/notes", json={"title": "光线", "content": content, "source": "manual"})
    assert created.status_code == 200 and not created.json()["frame_warning"]
    assert calls == [62.125]
    note_id = created.json()["id"]
    url = f"{base}/notes/{note_id}"
    edited = content + " [[IMG:125]]"
    response = client.put(url, json={"expected_version": created.json()["row_version"], "title": "光线", "content": edited})
    assert response.status_code == 200 and not response.json()["frame_warning"]
    assert calls == [62.125, 125]
    global_note = client.get(f"/api/series/{series_id}/notes").json()["videos"][0]["notes"][0]
    video_note = client.get(base + "/notes").json()["notes"][0]
    assert global_note["content"] == edited
    assert datetime.fromisoformat(created.json()["created_at"]).utcoffset() == timedelta(0)
    for note in (response.json(), global_note, video_note):
        assert note["created_at"] == created.json()["created_at"]
        assert note["updated_at"] == response.json()["updated_at"]
    workspace.clear_generated_artifacts(video_id)
    workspace.get_video_source(series_id, video_id).source_path.unlink()
    assert client.get(base + "/frames/62.125.jpg").content == b"frame 62.125"
    assert not client.put(url, json={"expected_version": response.json()["row_version"], "title": "光线", "content": edited}).json()["frame_warning"]
    exported = client.get(base + "/exports/notes.md")
    assert exported.status_code == 200
    indexed = workspace.get_rag_documents(series_id, video_id)[0]
    assert indexed["metadata"]["note_id"] == note_id
    for text in [exported.content.decode("utf-8-sig"), indexed["text"],
                 _build_notes_documents(workspace.get_video_notes(series_id, video_id))[0].text]:
        assert "01:02.125" in text and "02:05" in text
        assert "[[" not in text


def test_disabled_host_does_not_extract_frames_from_pasted_markers(stored_video, mysql_sessions):
    from backend.video_summary.infrastructure.persistence.sql_video_workspace import SqlVideoWorkspace

    local, series_id, video_id = stored_video
    workspace = SqlVideoWorkspace(session_factory=mysql_sessions, workspace_id=local.workspace_id,
        blob_store=local.blob_store, cache_root=local.cache_root, manual_note_frames_enabled=False)
    content = "文字 [[IMG:12]]"
    note = workspace.create_video_note(series_id, video_id, title="笔记", content=content, source="manual")
    assert "未启用" in note.frame_warning
    assert workspace.get_video_notes(series_id, video_id).notes[0].content == content
    assert workspace.list_artifacts(video_id=video_id, kind="note_frame") == []
