from __future__ import annotations

from backend.video_summary.infrastructure.persistence.models import ExternalMediaReference

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, Mock

from backend.video_summary.infrastructure.persistence.file_blob_store import FileBlobStore
from backend.video_summary.infrastructure.persistence.models import MediaObject
from backend.video_summary.library.models import VideoSourceDTO
from backend.video_summary.infrastructure.persistence.sql_video_workspace import SqlVideoWorkspace


class SqlWorkspaceStorageModeTests(unittest.TestCase):
    def _workspace(self, root: Path) -> tuple[SqlVideoWorkspace, MagicMock]:
        sessions = MagicMock()
        sessions.return_value.__enter__.return_value.execute.return_value.scalar.return_value = "series-1"
        workspace = SqlVideoWorkspace(
            session_factory=sessions,
            blob_store=FileBlobStore(root / "blobs"),
            cache_root=root / "cache",
            workspace_id="workspace-1",
        )
        workspace._control = Mock()
        workspace._control.create_video.return_value = "video-1"
        return workspace, sessions

    def _workspace_with_media_processor(self, root: Path) -> tuple[SqlVideoWorkspace, MagicMock, Mock]:
        sessions = MagicMock()
        sessions.return_value.__enter__.return_value.execute.return_value.scalar.return_value = "series-1"
        media_processor = Mock()
        workspace = SqlVideoWorkspace(
            session_factory=sessions,
            blob_store=FileBlobStore(root / "blobs"),
            cache_root=root / "cache",
            workspace_id="workspace-1",
            media_processor=media_processor,
        )
        workspace._control = Mock()
        workspace._control.create_video.return_value = "video-1"
        return workspace, sessions, media_processor

    def test_external_reference_records_only_the_original_path(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_path = root / "lesson.mp4"
            source_path.write_bytes(b"video")
            workspace, sessions = self._workspace(root)

            workspace._import_paths("series-1", [source_path], storage_mode="external_reference")

            row = sessions.begin.return_value.__enter__.return_value.add.call_args.args[0]
            self.assertIsInstance(row, ExternalMediaReference)
            self.assertEqual(row.source_path, str(source_path))
            self.assertFalse((root / "blobs").exists())

    def test_hardlink_import_shares_the_source_file(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_path = root / "lesson.mp4"
            source_path.write_bytes(b"video")
            workspace, sessions = self._workspace(root)

            workspace._import_paths("series-1", [source_path], storage_mode="hardlink")

            row = sessions.begin.return_value.__enter__.return_value.add.call_args.args[0]
            self.assertIsInstance(row, MediaObject)
            blob_path = root / "blobs" / "objects" / "media" / "video-1" / "source.mp4"
            self.assertTrue(source_path.samefile(blob_path))

    def test_hardlink_import_defers_separate_preview_until_first_playback(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_path = root / "lesson.mp4"
            source_path.write_bytes(b"original video")
            workspace, _, media_processor = self._workspace_with_media_processor(root)
            media_processor.needs_browser_playback_optimization.return_value = True

            def remux(preview_path: Path) -> Path:
                preview_path.write_bytes(b"optimized preview")
                return preview_path

            media_processor.ensure_browser_playable_mp4.side_effect = remux

            workspace._import_paths("series-1", [source_path], storage_mode="hardlink")

            source_blob = root / "blobs" / "objects" / "media" / "video-1" / "source.mp4"
            preview_blob = root / "blobs" / "objects" / "artifacts" / "video-1" / "browser_preview" / "preview.mp4"
            self.assertTrue(source_path.samefile(source_blob))
            self.assertEqual(source_path.read_bytes(), b"original video")
            self.assertFalse(preview_blob.exists())
            media_processor.ensure_browser_playable_mp4.assert_not_called()
            workspace.get_video_source = Mock(return_value=VideoSourceDTO(
                "series-1", "video-1", "lesson", source_blob.name, source_blob, root, False,
            ))
            workspace._materialize_browser_preview = Mock(return_value=None)
            preview = workspace.get_video_preview_source("series-1", "video-1")
            self.assertEqual(preview.source_path, preview_blob)
            self.assertTrue(source_path.samefile(source_blob))
            self.assertEqual(source_path.read_bytes(), b"original video")
            self.assertEqual(preview_blob.read_bytes(), b"optimized preview")
            media_processor.ensure_browser_playable_mp4.assert_called_once()

    def test_relink_updates_external_path_without_copying_video(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source_path = root / "replacement.mp4"
            source_path.write_bytes(b"video")
            workspace, sessions = self._workspace(root)
            external = ExternalMediaReference(video_id="video-1", source_path="C:/missing.mp4")
            # Relink resolves the video and its series' storage mode before touching the reference.
            sessions.return_value.__enter__.return_value.execute.return_value.mappings.return_value.first.return_value = {
                "id": "video-1", "storage_mode": "external_reference"}
            sessions.begin.return_value.__enter__.return_value.get.return_value = external

            workspace.relink_external_video(series_id="series-1", video_id="video-1", source_path=source_path)

            self.assertEqual(external.source_path, str(source_path))
            self.assertFalse((root / "blobs").exists())
