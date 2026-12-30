import asyncio
import json

import httpx
import pytest

from backend.mcp import video_series_client
from tests.backend.unit.updater.test_update import _asset, _changes, _write_zip
from updater import update


@pytest.mark.parametrize(("old_content", "states", "expected"), [
    (True, ("running", "failed"), "failed"),
    (False, ("queued", "succeeded"), "completed"),
])
def test_mcp_wait_uses_submitted_job_instead_of_previous_results(monkeypatch, old_content, states, expected):
    polls = []
    resource = {"type": "video", "id": "v"}
    job = {"job_id": "current", "status_url": "/api/jobs/current", "resource": resource}

    def respond(request):
        match request.method, request.url.path:
            case "POST", "/api/agent/series/s/process":
                data = {"status": "queued", "scope": "videos", "video_ids": ["v"], "jobs": [{**job, "status": "queued"}]}
            case "GET", "/api/jobs/current":
                polls.append(states[len(polls)])
                data = {**job, "status": polls[-1]}
            case "GET", "/api/videos":
                video = {"id": "v", "processed": old_content or "succeeded" in polls}
                data = {"series": [{"id": "s", "title": "series", "videos": [video]}]}
            case "GET", "/api/series/s/generate/status":
                data = {"job_id": "previous-batch", "snapshot": {"status": "failed"}}
            case "GET", "/api/videos/s/v/generate/status":
                data = {"job_id": "current", "snapshot": {"status": polls[-1] if polls else states[0]}}
            case _:
                raise AssertionError(request.url)
        return httpx.Response(200, json=data)

    monkeypatch.setattr(video_series_client, "PROCESS_POLL_INTERVAL_SECONDS", 0)
    client = video_series_client.VideoSeriesBackendClient(transport=httpx.MockTransport(respond))
    result = asyncio.run(client.process_series("s", video_ids=["v"], wait=True))
    assert polls == list(states)
    assert result["status"] == result["result"]["overall_status"] == expected
    assert result["result"]["videos"][0]["id"] == "v"


@pytest.mark.parametrize("state", ["queued", "retrying", "running", "cancelling"])
def test_active_video_beats_stale_series_status_and_old_content(state):
    videos = [{"processed": True, "generation": {"status": state}}]
    assert video_series_client._overall_status({"snapshot": {"status": "failed"}}, videos) == "processing"


@pytest.mark.parametrize("prepared", [True, False])
@pytest.mark.parametrize("failure", ["metadata", "commit"])
def test_update_rolls_back_immediately_when_final_write_fails(tmp_path, monkeypatch, prepared, failure):
    target = tmp_path / "src/value.py"
    target.parent.mkdir()
    target.write_text("before", encoding="utf-8")
    installed = tmp_path / update.INSTALLED_PATH
    installed.parent.mkdir()
    original = {"variant": "cpu", "app_version": "v0.1.0"}
    installed.write_text(json.dumps(original), encoding="utf-8")
    delta = tmp_path / "release/delta.zip"
    contents = {"src/value.py": "after"}
    changes = _changes("v0.1.0", "v0.2.0", contents)
    _write_zip(delta, {**contents, "changes.json": json.dumps(changes)})
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "version": "v0.2.0",
        "deltas": {"cpu": {"v0.1.0": {"from": "v0.1.0", "to": "v0.2.0", **_asset(delta)}}},
    }), encoding="utf-8")
    if prepared:
        update.prepare_update(root=tmp_path, manifest_url=str(manifest))
    write = update._write_json

    def fail_final_write(path, data):
        writing_version = path == installed and data.get("app_version") == "v0.2.0"
        committing = path == tmp_path / update.TRANSACTION_PATH and data.get("state") == "committed"
        if (failure == "metadata" and writing_version) or (failure == "commit" and committing):
            assert target.read_text(encoding="utf-8") == "after"
            raise OSError("injected write failure")
        write(path, data)

    monkeypatch.setattr(update, "_write_json", fail_final_write)
    with pytest.raises(OSError, match="injected write failure"):
        if prepared:
            update.apply_prepared_update(tmp_path)
        else:
            update.run_update(root=tmp_path, manifest_url=str(manifest))
    assert target.read_text(encoding="utf-8") == "before"
    assert json.loads(installed.read_text(encoding="utf-8")) == original
    assert not (tmp_path / update.TRANSACTION_PATH).exists()
