from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

from tests._api_fixtures import make_api_container, make_workspace_services

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from backend.local.http.app import create_app
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository
from backend.video_summary.infrastructure.persistence.models import Job, JobEvent
from backend.core.ids import new_ulid
from backend.external.ytdlp import ExternalVideoResolutionError
from backend.video_summary.infrastructure.persistence.job_worker import FailureCopy, SqlJobWorker, WorkerOptions
from backend.video_summary.library.usecases import GetSeriesMindmap, GetVideoSource, ListVideoLibrary


@pytest.fixture
def generation_client(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    container = make_api_container(
        job_repository=SqlJobRepository(mysql_sessions),
        services=make_workspace_services(
            workspace_id=workspace.workspace_id,
            list_video_library=ListVideoLibrary(workspace), get_video_source=GetVideoSource(workspace),
            get_series_mindmap=GetSeriesMindmap(workspace),
            linked_series_workspace=workspace,
        ),
    )
    return TestClient(create_app(container)), workspace.workspace_id, series_id, video_id


@pytest.mark.parametrize("hide_cause", [False, True], ids=["local", "cloud"])
@pytest.mark.parametrize("public_error", [True, False])
def test_worker_failure_reaches_job_and_sse_with_the_host_failure_copy(generation_client, mysql_sessions, public_error, hide_cause):
    # Local users run the app themselves and need the real cause; cloud customers must not see internals.
    client, workspace_id, _, video_id = generation_client
    job_id, operation = new_ulid(), new_ulid()
    error = ExternalVideoResolutionError("cookie_required", "Douyin rejected the session") if public_error else RuntimeError("pipeline-broke-here")
    with mysql_sessions.begin() as session:
        session.add(Job(id=job_id, workspace_id=workspace_id, resource_type="video", resource_id=video_id,
            operation=operation, status="queued", request_payload={}))
    repository = SqlJobRepository(mysql_sessions)
    claim = repository.claim(worker_id="error-contract", lease_seconds=120, operations=frozenset({operation}))
    async def fail(_claim, _reporter):
        raise error
    worker = SqlJobWorker(repository=repository,
        get_execution_services=lambda _: SimpleNamespace(job_operation_handlers={operation: fail}),
        options=WorkerOptions(worker_id="error-contract",
            failure_copy=FailureCopy(show_cause=False, support_hint="") if hide_cause else FailureCopy()))
    asyncio.run(worker._execute(claim))
    response = client.get(f"/api/jobs/{job_id}")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "failed"
    assert payload["failure_code"] == ("cookie_required" if public_error else "internal_error")
    if public_error:
        assert payload["failure_detail"] == str(error)
    events = client.get(f"/api/jobs/{job_id}/events")
    assert events.status_code == 200
    if not public_error:
        assert ("pipeline-broke-here" in response.text + events.text) is not hide_cause
    terminal = [json.loads(line.removeprefix("data: ")) for line in events.text.splitlines() if line.startswith("data: ")][-1]
    assert terminal["status"] == "failed"
    assert terminal["detail"] == payload["failure_detail"]


def test_series_progress_stays_bound_to_the_accepted_job(generation_client, mysql_sessions):
    client, workspace_id, series_id, _ = generation_client
    accepted, newer = new_ulid(), new_ulid()
    with mysql_sessions.begin() as session:
        for job_id, status in [(accepted, "succeeded"), (newer, "failed")]:
            session.add(Job(id=job_id, workspace_id=workspace_id, resource_type="series",
                resource_id=series_id, operation="generate_series_batch", status=status, request_payload={}))
    path = f"/api/series/{series_id}/generate/progress"
    response = client.get(path, params={"job_id": accepted})
    assert response.status_code == 200
    assert f'"job_id": "{accepted}"' in response.text
    assert '"status": "succeeded"' in response.text
    assert newer not in response.text
    assert client.get(path).status_code == 422
    assert client.get(path, params={"job_id": "missing"}).status_code == 404


@pytest.mark.parametrize("target,body,operation", [
    ("knowledge-cards", {}, "generate_video_knowledge_cards"),
    ("ai-summary", {"template": "tutorial"}, "generate_video_ai_summary"),
    ("mindmap", {"max_depth": 4}, "generate_video_mindmap"),
    ("series-mindmap", {"max_depth": 3}, "generate_series_mindmap"),
])
def test_submission_and_duplicate_request_persist_one_job(generation_client, mysql_sessions, target, body, operation) -> None:
    client, workspace_id, series_id, video_id = generation_client
    is_series = target == "series-mindmap"
    url = f"/api/series/{series_id}/mindmap/generate" if is_series else f"/api/videos/{series_id}/{video_id}/{target}/generate"
    first = client.post(url, json=body)
    repeated = client.post(url, json=body)

    assert first.status_code == repeated.status_code == 202
    assert first.json()["job_id"] == repeated.json()["job_id"]
    assert first.json()["status"] == repeated.json()["status"] == "queued"
    with mysql_sessions() as session:
        jobs = session.scalars(select(Job).where(Job.workspace_id == workspace_id)).all()
        events = session.scalars(select(JobEvent).join(Job).where(Job.workspace_id == workspace_id)).all()
    assert len(jobs) == len(events) == 1
    job = jobs[0]
    assert job.id == first.json()["job_id"] == events[0].job_id
    assert job.resource_id == (series_id if is_series else video_id)
    assert job.resource_type == ("series" if is_series else "video")
    assert job.operation == operation
    expected_payload = {"series_id": series_id, **body}
    if not is_series:
        expected_payload["video_id"] = video_id
    expected_payload["_execution_context"] = {
        "actor_id": "test-user",
        "request_id": first.headers["X-Request-ID"],
    }
    assert {key: job.request_payload[key] for key in expected_payload} == expected_payload


@pytest.mark.parametrize("target", ["knowledge-cards", "mindmap"])
def test_missing_video_does_not_create_job(generation_client, mysql_sessions, target) -> None:
    client, workspace_id, series_id, _ = generation_client
    response = client.post(f"/api/videos/{series_id}/missing/{target}/generate", json={})
    assert response.status_code == 404
    with mysql_sessions() as session:
        assert session.scalar(select(Job.id).where(Job.workspace_id == workspace_id)) is None


@pytest.mark.parametrize("path", [
    "/api/videos/{series_id}/{video_id}/mindmap/generate/progress",
    "/api/series/{series_id}/mindmap/generate/progress",
])
def test_removed_progress_endpoint_is_not_registered(generation_client, path) -> None:
    client, _, series_id, video_id = generation_client
    assert client.get(path.format(series_id=series_id, video_id=video_id)).status_code == 404


def test_series_mindmap_returns_the_persisted_tree(generation_client, stored_video) -> None:
    client, _, series_id, _ = generation_client
    workspace, _, _ = stored_video
    tree = {"id": "root", "title": "Series map", "children": [{"id": "child", "title": "Chapter", "children": []}]}
    workspace.save_series_mindmap(series_id, mindmap=tree)
    response = client.get(f"/api/series/{series_id}/mindmap")
    assert response.status_code == 200
    assert response.json() == tree


def test_agent_video_job_can_be_recovered_and_cancelled_by_id(generation_client) -> None:
    client, _, series_id, video_id = generation_client
    submitted = client.post(
        f"/api/agent/series/{series_id}/process",
        json={"video_ids": [video_id], "processing_mode": "summary"},
    )
    assert submitted.status_code == 200
    jobs = submitted.json()["jobs"]
    assert len(jobs) == 1
    job_id = jobs[0]["job_id"]
    assert jobs[0]["resource"] == {"type": "video", "id": video_id}

    recovered = client.get(f"/api/videos/{series_id}/{video_id}/generate/status")
    assert recovered.status_code == 200
    assert recovered.json()["job_id"] == job_id
    assert recovered.json()["snapshot"]["status"] == "queued"

    cancelled = client.post(f"/api/jobs/{job_id}/cancel")
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    after_cancel = client.get(f"/api/videos/{series_id}/{video_id}/generate/status")
    assert after_cancel.json()["job_id"] == job_id
    assert after_cancel.json()["snapshot"]["status"] == "cancelled"


def test_digest_job_publishes_only_on_success_and_tracks_inputs(generation_client, stored_video, mysql_sessions):
    from unittest.mock import AsyncMock, Mock
    from backend.video_summary.infrastructure.llm.series_digest import generate_series_digest
    from backend.video_summary.infrastructure.persistence.models import Summary
    from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository

    client, workspace_id, series_id, video_id = generation_client
    workspace = stored_video[0]
    path = f"/api/series/{series_id}/digest"
    assert client.post(path + "/generate").status_code == 400
    with mysql_sessions.begin() as session:
        session.add(Summary(video_id=video_id, content_version=1, title="Lecture", markdown="", content_format_version=1,
                            payload={"core_problem": "why?", "chapters": [{"title": "intro", "summary": "excluded"}]}))
    assert workspace.list_series()[0].videos[0].core_problem == "why?"
    control = SqlControlPlaneRepository(mysql_sessions)
    control.create_video(series_id=series_id, title="unfinished", source_kind="local")
    response = client.post(path + "/generate")
    assert response.status_code == 202
    job_id = response.json()["job_id"]
    assert client.post(path + "/generate").json()["job_id"] == job_id
    assert client.get(path).json()["job_id"] == job_id
    repo = SqlJobRepository(mysql_sessions)
    operation = "generate_series_digest"
    gateway = SimpleNamespace(output_language="en", acomplete_text=AsyncMock(return_value='{"kind":"topic","intro":"**Digest** <script>"}'))
    context = SimpleNamespace(window_tokens=4096, reserved_output_tokens=512, direct_summary_threshold_ratio=0.8)

    async def execute(claim, reporter):
        await generate_series_digest(workspace, claim.resource_id, gateway, context, reporter)

    worker = SqlJobWorker(repository=repo, get_execution_services=lambda _: SimpleNamespace(
        job_operation_handlers={operation: execute}), options=WorkerOptions(worker_id="digest"))
    claim = repo.claim(worker_id="digest", lease_seconds=120, operations=frozenset({operation}))
    assert claim.id == job_id
    asyncio.run(worker._execute(claim))
    assert client.get(f"/api/jobs/{job_id}").json()["status"] == "succeeded"
    messages = gateway.acomplete_text.await_args.args[0]
    assert "in English" in messages[0]["content"]
    assert "why?" in messages[1]["content"] and "excluded" not in messages[1]["content"]
    assert "unfinished" not in messages[1]["content"]
    assert client.get(path).json()["stale"] is False
    assert client.get(path).json()["payload"]["intro"] == "**Digest** <script>"
    assert client.get(path).json()["episodes"][0]["text"] == "why?"
    assert "**Digest** <script>" in client.get(path + "/export").text
    html = client.get(path + "/export?format=html").text
    assert "<strong>Digest</strong>" in html and "<script>" not in html
    with mysql_sessions.begin() as session:
        session.get(Summary, video_id).content_version += 1
    assert client.get(path).json()["stale"] is True
    gateway.acomplete_text.side_effect = RuntimeError("model failed")
    with pytest.raises(RuntimeError, match="model failed"):
        asyncio.run(execute(claim, Mock()))
    assert client.get(path).json()["content"] == "**Digest** <script>"
    gateway.acomplete_text.side_effect = None
    asyncio.run(execute(claim, Mock()))
    assert client.get(path).json()["stale"] is False
    control.create_video(series_id=series_id, title="new", source_kind="local")
    assert client.get(path).json()["stale"] is True
    pending = client.post(path + "/generate").json()["job_id"]
    assert client.post(f"/api/jobs/{pending}/cancel").is_success
    assert client.get(path).json()["content"] == "**Digest** <script>"


def test_digest_uses_library_titles_instead_of_upload_positions(stored_video, mysql_sessions):
    from unittest.mock import AsyncMock, Mock
    from backend.video_summary.infrastructure.llm.series_digest import generate_series_digest
    from backend.video_summary.infrastructure.persistence.control_plane_repository import SqlControlPlaneRepository
    from backend.video_summary.infrastructure.persistence.models import Summary

    workspace, series_id, _ = stored_video
    control = SqlControlPlaneRepository(mysql_sessions)
    titles = ["第100集 开放问题", "第38集 应用", "第9集 概念"]
    for title in titles:
        video_id = control.create_video(series_id=series_id, title=title, source_kind="local")
        with mysql_sessions.begin() as session:
            session.add(Summary(video_id=video_id, content_version=1, title="模型生成的标题", markdown="",
                                content_format_version=1, payload={"title": "旧标题", "core_problem": "示例问题"}))

    gateway = SimpleNamespace(output_language="auto", acomplete_text=AsyncMock(return_value='{"kind":"topic","intro":"摘要"}'))
    context = SimpleNamespace(window_tokens=4096, reserved_output_tokens=512, direct_summary_threshold_ratio=0.8)
    asyncio.run(generate_series_digest(workspace, series_id, gateway, context, Mock()))

    gateway.acomplete_text.assert_awaited_once()
    records = [json.loads(line) for line in gateway.acomplete_text.await_args.args[0][1]["content"].splitlines()]
    assert [record["title"] for record in records] == [titles[2], titles[1], titles[0]]
    assert all("episode" not in record for record in records)


def test_digest_reduces_batches_and_stops_before_publishing_on_cancel():
    from unittest.mock import AsyncMock, Mock
    from backend.video_summary.infrastructure.llm.series_digest import generate_series_digest
    from backend.video_summary.generation.usecases.generate_summary import GenerateCancelledError

    workspace = Mock()
    titles = ["第38集 应用", "第9集 概念", "第100集 问题", "第22集 方法", "附录"]
    workspace.series_digest_source.return_value = SimpleNamespace(
        title="Series", versions={},
        summaries=[{"video_id": title, "title": title, "core_problem": "题" * 300} for title in titles],
    )
    workspace.series_digest_source.return_value.summaries[0]["core_problem"] = "题" * 1200
    gateway = SimpleNamespace(output_language="auto", acomplete_text=AsyncMock(return_value='{"kind":"topic","intro":"short"}'))
    context = SimpleNamespace(window_tokens=1600, reserved_output_tokens=100, direct_summary_threshold_ratio=0.8)
    reporter = Mock()
    asyncio.run(generate_series_digest(workspace, "s", gateway, context, reporter))
    assert gateway.acomplete_text.await_count > 2
    chunks = [call.args[0][1]["content"] for call in gateway.acomplete_text.await_args_list[:-1]]
    assert sum(titles[0] in chunk for chunk in chunks) > 1
    assert all(any(title in chunk for title in titles) for chunk in chunks)
    final_input = gateway.acomplete_text.await_args.args[0][1]["content"]
    assert final_input.count("short") >= 2
    assert all(title in final_input for title in titles)
    reporter.raise_if_cancelled.side_effect = [None, GenerateCancelledError("cancelled")]
    with pytest.raises(GenerateCancelledError):
        asyncio.run(generate_series_digest(workspace, "s", gateway, context, reporter))
    workspace.save_series_digest.assert_called_once()
