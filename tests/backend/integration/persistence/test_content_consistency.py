"""MySQL regressions for edits, regeneration and media lifecycle operations."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Barrier
from types import SimpleNamespace

import pytest
from PIL import Image
from sqlalchemy import event, select

from backend.api.routes.videos import get_video_transcript_markdown
from backend.core.citations import CitationReference
from backend.core.errors import NoteVersionConflict
from backend.local.routes import local_import
from backend.video_summary.domain.models import ManualTranscriptInput
from backend.video_summary.generation.renderers import render_markdown
from backend.video_summary.infrastructure.persistence.execution_context import bind_execution_claim
from backend.video_summary.infrastructure.persistence.job_repository import SqlJobRepository
from backend.video_summary.infrastructure.persistence.models import Job, MediaObject, Transcript, Video
from backend.video_summary.infrastructure.subtitle_transcripts import (
    CleanedTranscriptProvider,
    ManualSrtTranscriptProvider,
    parse_srt_transcript,
)
from backend.video_summary.library.markdown_exports import render_transcript_markdown
from tests.backend.integration.persistence.test_generation_stage_cache import Pipeline
from tests.backend.integration.persistence.test_linked_series_workspace_ids import _linked_series


@pytest.fixture
def generate(stored_video, tmp_path, mysql_sessions):
    """Create a fresh workflow per job so only persisted data can survive a restart."""
    workspace, series_id, video_id = stored_video
    jobs = SqlJobRepository(mysql_sessions)

    def run(mode="summary", **options):
        operation = f"generate_{mode}"
        submitted = jobs.submit(
            workspace_id=workspace.workspace_id, resource_type="video", resource_id=video_id,
            operation=operation, request_payload={"series_id": series_id, "processing_mode": mode},
            active_key=f"video:{video_id}:{operation}", idempotency_scope_id=None, idempotency_key=None,
        )
        claim = jobs.claim(worker_id="generation", lease_seconds=120, operations=frozenset({operation}))
        assert claim.id == submitted.id
        pipeline = Pipeline(stored_video, tmp_path / claim.id)
        use_case = pipeline.workflow.application.use_case
        use_case._manual_transcript_provider = ManualSrtTranscriptProvider()
        use_case._saved_transcript_provider = CleanedTranscriptProvider()
        with bind_execution_claim(claim):
            asyncio.run(pipeline.generator.run(
                series_id=series_id, video_id=video_id, processing_mode=mode, job_id=claim.id,
                worker_id=claim.worker_id, lease_token=claim.lease_token, **options,
            ))
            jobs.succeed(claim, detail="done")

    return run


@pytest.fixture
def uploaded():
    srt = "1\n00:00:01,100 --> 00:00:01,350\nShort\n\n2\n00:00:01,630 --> 00:00:02,780\nLong\n"
    return ManualTranscriptInput(transcript=parse_srt_transcript(srt), raw_srt=srt, filename="lesson.srt")


def _correction():
    return render_transcript_markdown({
        "title": "Video", "segments": [{"start_seconds": 0, "end_seconds": 3, "text": "Corrected"}],
    })


def _summary_edit(workspace, series_id, video_id):
    payload = workspace.get_video_summary(series_id, video_id).summary
    return render_markdown({**payload, "title": "Edited summary"})


def test_edit_ai_summary_preserves_citations_but_regeneration_can_clear_them(stored_video):
    workspace, sid, vid = stored_video
    citation = CitationReference(id="a", label="1", source_type="video", search_scope="video")
    workspace.save_video_ai_summary(sid, vid, title="Original", content="Old", citations=[citation])
    workspace.update_video_ai_summary(sid, vid, title="Edited", content="Corrected")
    saved = workspace.get_video_ai_summary(sid, vid)
    assert (saved.title, saved.content, saved.citations) == ("Edited", "Corrected", [citation])
    workspace.save_video_ai_summary(sid, vid, title="New", content="Regenerated", citations=[])
    assert workspace.get_video_ai_summary(sid, vid).citations == []


def test_linked_appends_merge_stale_inputs_and_preserve_renames_and_deletions(stored_video, mysql_sessions):
    workspace = stored_video[0]
    series = workspace.save_linked_series(_linked_series())
    sid = series.series_id
    first = series.videos[0]
    second, third, fourth = (replace(first, item_index=i, title=f"Episode {i}") for i in (2, 3, 4))

    def rows():
        with mysql_sessions() as session:
            return dict(session.execute(
                select(Video.external_source_id, Video.title).where(Video.series_id == sid)
            ).all())

    with mysql_sessions() as session:
        vid = session.scalars(select(Video.id).where(Video.series_id == sid)).one()
    assert workspace.rename_video(sid, vid, "My title")
    workspace.append_linked_video(series=series, video=second)
    assert rows()[first.video_id] == "My title"
    assert workspace.delete_video(sid, vid)
    assert [item.video_id for item in workspace.get_linked_series(sid).videos] == [second.video_id]

    # Both callers resolved their target before the rename, deletion and first append.
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(workspace.append_linked_video, series=series, video=item) for item in (third, fourth)]
        for future in pending:
            future.result(timeout=10)
    expected = {item.video_id: item.title for item in (second, third, fourth)}
    assert rows() == expected
    metadata = workspace.get_linked_series(sid).videos
    assert len(metadata) == len(expected)
    assert {item.video_id: item.title for item in metadata} == expected


def test_simultaneous_summary_and_transcript_edits_both_survive(stored_video, generate):
    workspace, sid, vid = stored_video
    generate()
    start = Barrier(2)

    def edit(save, markdown):
        start.wait(timeout=5)
        return save(sid, vid, markdown=markdown)

    with ThreadPoolExecutor(max_workers=2) as pool:
        summary = pool.submit(edit, workspace.update_video_summary, _summary_edit(*stored_video))
        transcript = pool.submit(edit, workspace.update_video_transcript, _correction())
        assert summary.result(timeout=10) is not None
        assert transcript.result(timeout=10) is not None
    assert workspace.get_video_summary(sid, vid).title == "Edited summary"
    assert workspace.get_video_transcript(sid, vid).segments[0].text == "Corrected"


def test_invalid_transcript_does_not_block_retry_or_delete(stored_video, generate, mysql_sessions):
    workspace, sid, vid = stored_video
    generate()
    before = workspace.get_video_transcript(sid, vid)
    with pytest.raises(ValueError):
        workspace.update_video_transcript(sid, vid, markdown="# Video Transcript\n## Transcript\n### 00:05 - 00:01\nX")
    assert workspace.get_video_transcript(sid, vid) == before
    with mysql_sessions() as session:
        assert session.scalar(select(Job.id).where(Job.resource_id == vid, Job.active_key.is_not(None))) is None
    assert workspace.update_video_transcript(sid, vid, markdown=_correction()).segments[0].text == "Corrected"
    assert workspace.delete_video(sid, vid)


@pytest.mark.parametrize("failure", ["staging", "media_insert"])
def test_failed_copy_leaves_no_video_and_same_file_can_be_retried(stored_video, tmp_path, monkeypatch, failure):
    workspace, sid, vid = stored_video
    source = tmp_path / "sample.mp4"
    source.write_bytes(b"another video")
    monkeypatch.setattr(workspace, "_media_preview_enabled", False)

    def disk_full(*args, **kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as fault:
        if failure == "staging":
            fault.setattr(workspace.blob_store, "put_staging", disk_full)
        else:
            event.listen(MediaObject, "before_insert", disk_full)
        try:
            with pytest.raises(OSError, match="disk full"):
                workspace.import_local_series_videos_from_paths(series_id=sid, source_paths=[source])
        finally:
            if failure == "media_insert":
                event.remove(MediaObject, "before_insert", disk_full)
    assert [item.id for item in workspace.list_series()[0].videos] == [vid]
    assert not any(path.is_file() for path in workspace.blob_store.root.rglob("*"))
    videos = workspace.import_local_series_videos_from_paths(series_id=sid, source_paths=[source])
    added, = [item for item in videos if item.id != vid]
    assert workspace.get_video_source(sid, added.id).source_path.read_bytes() == source.read_bytes()


@pytest.mark.parametrize("edited", [False, True], ids=["uploaded", "edited"])
def test_regeneration_preserves_human_transcript_until_explicit_reset(
    stored_video, generate, uploaded, edited, mysql_sessions,
):
    workspace, sid, vid = stored_video
    generate(manual_transcript=uploaded)
    if edited:
        workspace.update_video_transcript(sid, vid, markdown=_correction())
    expected = workspace.get_video_transcript(sid, vid).segments
    assert expected[0].text == ("Corrected" if edited else "Short")
    generate()
    assert workspace.get_video_transcript(sid, vid).segments == expected
    if edited:
        with mysql_sessions() as session:
            assert session.get(Transcript, vid).source_type == "edited"
    generate(use_saved_manual_transcript=False)
    assert workspace.get_video_transcript(sid, vid).segments[0].text == "enhancer-1:asr-1:test video"


def test_transcript_only_preserves_existing_edited_summary(stored_video, generate):
    workspace, sid, vid = stored_video
    generate()
    workspace.update_video_summary(sid, vid, markdown=_summary_edit(*stored_video))
    before = workspace.get_video_summary(sid, vid)
    assert before.title == "Edited summary"
    generate("transcript")
    assert workspace.get_video_summary(sid, vid) == before


def test_note_rejects_stale_tab_without_overwriting_new_content(stored_video):
    workspace, sid, vid = stored_video
    note = workspace.create_video_note(sid, vid, title="Original", content="Old", source="manual")
    stale = workspace.get_video_notes(sid, vid).notes[0]
    saved = workspace.update_video_note(
        sid, vid, note.id, title=note.title, content="New", expected_version=note.row_version,
    )
    assert saved.row_version > stale.row_version
    with pytest.raises(NoteVersionConflict):
        workspace.update_video_note(
            sid, vid, stale.id, title="Renamed", content=stale.content, expected_version=stale.row_version,
        )
    current = workspace.get_video_notes(sid, vid).notes[0]
    assert (current.title, current.content, current.row_version) == ("Original", "New", saved.row_version)


def test_single_file_relink_does_not_replace_intact_sibling(stored_video, tmp_path, monkeypatch):
    workspace = stored_video[0]
    monkeypatch.setattr(workspace, "_media_preview_enabled", False)
    original, replacement = tmp_path / "original", tmp_path / "replacement"
    for folder in (original, replacement):
        folder.mkdir()
        for name in ("A.mp4", "B.mp4"):
            (folder / name).write_bytes((folder.name + name).encode())
    series = workspace.import_local_series_from_paths(
        title="Pair", source_paths=[original / "A.mp4", original / "B.mp4"], storage_mode="copy",
    )
    ids = {item.title: item.id for item in series.videos}

    def path(label):
        return workspace.get_video_source(series.id, ids[label]).source_path

    sibling = path("B")
    path("A").rename(tmp_path / "missing.mp4")
    monkeypatch.setattr(local_import, "select_local_media_paths", lambda **kwargs: [str(replacement / "A.mp4")])
    result = local_import.relink_external_video(series.id, ids["A"], SimpleNamespace(
        linked_series_workspace=workspace, get_video_source=SimpleNamespace(run=workspace.get_video_source),
    ))
    assert result["relinked_count"] == 1
    assert path("A").read_bytes() == (replacement / "A.mp4").read_bytes()
    assert path("B") == sibling
    assert sibling.read_bytes() == (original / "B.mp4").read_bytes()


def test_edit_and_regeneration_keep_ai_summary_images_but_cleanup_removes_unused_frames(stored_video, generate, tmp_path):
    workspace, sid, vid = stored_video
    generate()
    for name in ("1.jpg", "2.jpg"):
        frame = tmp_path / name
        Image.new("RGB", (64, 36)).save(frame)
        workspace.save_binary_artifact(video_id=vid, kind="note_frame", source_path=frame)
    workspace.save_video_ai_summary(sid, vid, title="Title", content="[[IMG:1]]")
    workspace.update_video_transcript(sid, vid, markdown=_correction())
    assert workspace.materialize_artifact(video_id=vid, kind="note_frame", filename="1.jpg").is_file()
    generate()
    assert workspace.get_video_ai_summary(sid, vid).content == "[[IMG:1]]"
    kept = workspace.materialize_artifact(video_id=vid, kind="note_frame", filename="1.jpg")
    assert kept.read_bytes() == (tmp_path / "1.jpg").read_bytes()
    assert workspace.materialize_artifact(video_id=vid, kind="note_frame", filename="2.jpg") is None


def test_transcript_markdown_edit_preserves_subsecond_boundaries(stored_video, generate, uploaded):
    workspace, sid, vid = stored_video
    generate(manual_transcript=uploaded)
    services = SimpleNamespace(
        list_video_library=SimpleNamespace(run=lambda: SimpleNamespace(series=workspace.list_series())),
        get_video_transcript=SimpleNamespace(run=workspace.get_video_transcript),
    )
    markdown = get_video_transcript_markdown(sid, vid, services)["markdown"]
    workspace.update_video_transcript(sid, vid, markdown=markdown.replace("Long", "Corrected"))
    saved = workspace.get_video_transcript(sid, vid).segments
    assert [(item.start_seconds, item.end_seconds, item.text) for item in saved] == [
        (1.1, 1.35, "Short"), (1.63, 2.78, "Corrected"),
    ]
