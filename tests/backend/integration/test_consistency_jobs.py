from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from backend.agent.memory.context import AgentContext
from backend.agent.memory.messages import MemoryMessageCompactor
from backend.agent.schemas.action_plan import AgentActionPlan, AgentTurnResult
from backend.agent_graph.runtime.session_recorder import AgentGraphSessionRecorder
from backend.core.ids import new_ulid
from backend.core.errors import SessionVersionConflict
from backend.local.http.app import create_app
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository
from backend.video_summary.infrastructure.persistence.models import Job
from backend.video_summary.infrastructure.persistence.sql_agent_session_store import SqlAgentSessionStore
from backend.video_summary.library.models import LibraryVideoCardDTO
from tests.backend.integration.api.test_linked_api import _build_container


@pytest.mark.parametrize("interruption", ["create", "append", "clear"])
def test_stale_turn_cannot_overwrite_changes_during_compaction(stored_video, mysql_sessions, interruption):
    workspace, series_id, _ = stored_video
    store = SqlAgentSessionStore(mysql_sessions, workspace_id=workspace.workspace_id)
    recorder = AgentGraphSessionRecorder(session_store=store)
    context = AgentContext(session_id=new_ulid(), series_id=series_id)

    def save(target, question):
        target.persist_turn(
            snapshot=store.get_snapshot(context.session_id),
            session_id=context.session_id, context=context, user_message=question, result={},
            turn_result=AgentTurnResult(
                assistant_message=f"reply-{question}", plan=AgentActionPlan(scope_type="series"),
            ),
        )

    def interleave(messages):
        # A second request commits after the old history was read, before it is saved.
        if interruption == "clear":
            recorder.clear_session(context.session_id)
        else:
            save(recorder, "second")
        return messages

    if interruption != "create":
        save(recorder, "first")
    compactor = Mock(spec=MemoryMessageCompactor)
    compactor.compact_if_needed.side_effect = interleave
    delayed = AgentGraphSessionRecorder(session_store=store, memory_compactor=compactor)
    with pytest.raises(SessionVersionConflict):
        save(delayed, "stale")
    snapshot = store.get_snapshot(context.session_id)
    if interruption == "clear":
        assert snapshot is None
    else:
        initial = [] if interruption == "create" else ["first", "reply-first"]
        assert [message.content for message in snapshot.messages] == [*initial, "second", "reply-second"]


def test_expired_lease_replay_distinguishes_recovery_from_terminal_failure(stored_video, mysql_sessions):
    workspace, series_id, video_id = stored_video
    repository = SqlJobRepository(mysql_sessions)
    operation = new_ulid()
    job = repository.submit(
        workspace_id=workspace.workspace_id, resource_type="video", resource_id=video_id, operation=operation,
        request_payload={"series_id": series_id}, active_key=operation, idempotency_scope_id=None, idempotency_key=None,
    )

    def claim():
        return repository.claim(worker_id="worker", lease_seconds=60, operations=frozenset({operation}))

    for _ in range(2):
        assert claim().id == job.id
        with mysql_sessions.begin() as session:
            row = session.get(Job, job.id)
            row.max_attempts = 2
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    assert claim() is None
    events = repository.events(job.id, workspace_id=workspace.workspace_id, after_sequence=0)
    assert [(event.stage, event.status) for event in events] == [
        ("queued", "queued"), ("claimed", "running"), ("lease_recovered", "retrying"),
        ("claimed", "running"), ("lease_lost", "failed"),
    ]


def test_invalid_last_video_rejects_entire_agent_submission():
    container = _build_container()
    response = TestClient(create_app(container)).post(
        "/api/agent/series/series-1/process", json={"video_ids": ["BV1xx411c7mD", "missing"]},
    )
    assert response.status_code == 404
    assert container.job_repository.agent_submissions == []


def test_agent_submission_returns_accepted_jobs_if_second_video_disappears(monkeypatch):
    container = _build_container(videos=[
        LibraryVideoCardDTO(id=name, title=name, source_name=f"{name}.mp4", processed=False, status="pending")
        for name in ("first", "second")
    ])
    submit = container.job_repository.submit

    def submit_while_deleting(**kwargs):
        if kwargs["resource_id"] == "second":
            raise LookupError("video not found in workspace")
        return submit(**kwargs)

    monkeypatch.setattr(container.job_repository, "submit", submit_while_deleting)
    response = TestClient(create_app(container)).post(
        "/api/agent/series/series-1/process", json={"video_ids": ["first", "second"]},
    )
    assert response.is_success
    payload = response.json()
    assert payload["status"] == "partial"
    assert [(job["resource"]["id"], job["job_id"]) for job in payload["jobs"]] == [("first", "job-1")]
    assert [error["video_id"] for error in payload["errors"]] == ["second"]
