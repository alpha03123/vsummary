"""Upgrade a separate pre-fix database without modifying the suite's shared schema."""

import os
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import text

from backend.core.ids import new_ulid
from backend.local.persistence.managed_mysql import ManagedLocalMySql
from backend.video_summary.infrastructure.persistence.control_plane_repository import (
    SqlControlPlaneRepository,
)
from backend.video_summary.infrastructure.persistence.database import (
    create_session_factory,
)
from backend.video_summary.infrastructure.persistence.migrate import (
    build_alembic_config,
)
from backend.video_summary.infrastructure.persistence.models import Job, Transcript


def _seed_old_schema(options):
    command.upgrade(build_alembic_config(options), "0025_digest_payload")
    sessions = create_session_factory(options)
    try:
        repo = SqlControlPlaneRepository(sessions)
        wid = repo.create_workspace(owner_scope_id=new_ulid(), title="Upgrade")
        sid = repo.create_series(workspace_id=wid, title="History", position=1)
        histories = {
            "manual_srt": ["upload", "summary_edit"],
            "edited": ["transcript_edit", "summary_edit"],
            "generated": ["upload", "generate_summary"],
        }
        for expected, operations in histories.items():
            vid = repo.create_video(series_id=sid, title=expected, source_kind="video")
            with sessions.begin() as db:
                db.add(
                    Transcript(
                        video_id=vid,
                        content_version=len(operations),
                        language="zh",
                        source_type="generated",
                    )
                )
                for version, operation in enumerate(operations, 1):
                    upload = operation == "upload"
                    db.add(
                        Job(
                            id=new_ulid(),
                            workspace_id=wid,
                            resource_type="video",
                            resource_id=vid,
                            operation="generate_summary" if upload else operation,
                            status="succeeded",
                            request_payload={"manual_transcript": {"filename": "a.srt"}}
                            if upload
                            else {},
                            result_content_version=version,
                        )
                    )
        with sessions.begin() as db:
            for operation, status, stage in [
                ("transcript_edit", "queued", "queued"),
                ("generate_summary", "failed", "lease_lost"),
                ("generate_transcript", "queued", "queued"),
            ]:
                jid = new_ulid()
                db.add(
                    Job(
                        id=jid,
                        workspace_id=wid,
                        resource_type="video",
                        resource_id=vid,
                        operation=operation,
                        status=status,
                        active_key=jid if status == "queued" else None,
                        request_payload={},
                    )
                )
                db.flush()
                db.execute(
                    text(
                        "INSERT INTO job_events (id,job_id,sequence,stage) VALUES (:id,:job,1,:stage)"
                    ),
                    {"id": new_ulid(), "job": jid, "stage": stage},
                )
    finally:
        sessions.kw["bind"].dispose()


def test_upgrade_recovers_origins_and_releases_only_abandoned_edits(tmp_path):
    home = os.environ.get("VSUMMARY_TEST_MYSQL_HOME")
    if not home:
        pytest.skip(
            "Run tools/run_backend_tests.py with --mysql-home for isolated upgrade tests."
        )
    runtime = ManagedLocalMySql(mysql_home=Path(home), data_root=tmp_path)
    try:
        options = runtime.start_and_migrate(before_migrate=_seed_old_schema)
        sessions = create_session_factory(options)
        try:
            with sessions() as db:
                origins = db.execute(
                    text(
                        "SELECT v.title,t.source_type FROM videos v JOIN transcripts t ON t.video_id=v.id"
                    )
                ).all()
                assert len(origins) == 3 and all(
                    title == source for title, source in origins
                )
                assert (
                    db.scalar(
                        text("SELECT status FROM job_events WHERE stage='lease_lost'")
                    )
                    == "failed"
                )
                assert (
                    db.scalar(
                        text(
                            "SELECT count(*) FROM jobs WHERE failure_code='interrupted_edit' AND active_key IS NULL"
                        )
                    )
                    == 1
                )
                assert (
                    db.scalar(
                        text(
                            "SELECT count(*) FROM jobs WHERE status='queued' AND active_key IS NOT NULL"
                        )
                    )
                    == 1
                )
        finally:
            sessions.kw["bind"].dispose()
    finally:
        runtime.stop()
