from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from tests._api_fixtures import make_api_container
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.local.http.app import create_app


class ApplicationUpdateApiTests(unittest.TestCase):
    def test_source_reads_version_and_local_history_without_contacting_update_servers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "VERSION").write_text("v0.6.5\n", encoding="utf-8-sig")
            (root / "CHANGELOG.md").write_text(
                "# Changelog\n## 未发布\n- 开发中\n## v0.6.5\n### Feature\n- 已发布\n"
                "## 无效段落\n忽略\n## v0.6.4\n- 修复\n",
                encoding="utf-8",
            )
            with TestClient(create_app(make_api_container(root_dir=Path(temp_dir)))) as client, patch(
                "urllib.request.urlopen"
            ) as request:
                response = client.get("/api/application-update")
                request.assert_not_called()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["installation_kind"], "source")
        self.assertEqual(response.json()["current_version"], "v0.6.5")
        self.assertEqual(response.json()["release_notes"], [
            {"version": "未发布", "body": "- 开发中"},
            {"version": "v0.6.5", "body": "### Feature\n- 已发布"},
            {"version": "v0.6.4", "body": "- 修复"},
        ])
        self.assertFalse(response.json()["update_available"])

    def test_source_can_read_version_and_history_independently(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            with TestClient(create_app(make_api_container(root_dir=root))) as client:
                version_file = root / "VERSION"
                self.assertEqual(client.get("/api/application-update").json()["current_version"], "源码版")
                version_file.write_text("v0.6.5")
                status = client.get("/api/application-update").json()
                self.assertEqual(status["current_version"], "v0.6.5")
                self.assertEqual(status["release_notes"], [])
                version_file.write_text("  \n")
                (root / "CHANGELOG.md").write_text("".join(f"## v1.0.{n}\n- body\n" for n in range(23, 0, -1)))
                status = client.get("/api/application-update").json()
                self.assertEqual(status["current_version"], "源码版")
                self.assertEqual(len(status["release_notes"]), 20)

    def test_unreachable_manifest_preserves_pack_identity_and_blocks_apply_until_retry(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            _prepare_pack(root)
            (root / "VERSION").write_text("v0.3.8", encoding="utf-8")
            config = root / "updater" / "config.json"
            original = config.read_text(encoding="utf-8")
            config.write_text(json.dumps({"manifest_url": "https://example.test/manifest.json"}), encoding="utf-8")
            with TestClient(create_app(make_api_container(root_dir=root))) as client, patch(
                "urllib.request.urlopen", side_effect=TimeoutError("offline")
            ), patch("backend.local.routes.settings.schedule_update") as schedule:
                response = client.get("/api/application-update")
                self.assertEqual(response.status_code, 200)
                status = response.json()
                self.assertEqual(status["installation_kind"], "pack")
                self.assertEqual(status["current_version"], "v0.3.9")
                self.assertEqual(status["variant"], "cpu")
                self.assertTrue(status["check_failed"])
                self.assertFalse(status["can_apply"])
                self.assertIsNone(status["latest_version"])
                apply = client.post("/api/application-update/apply")
                self.assertEqual(apply.status_code, 409)
                self.assertEqual(apply.json()["detail"], status["message"])
                schedule.assert_not_called()

                config.write_text(original, encoding="utf-8")
                retry = client.get("/api/application-update").json()
                self.assertFalse(retry["check_failed"])
                self.assertTrue(retry["can_apply"])

    def test_pack_status_and_apply_reuse_the_delta_update_path(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            _prepare_pack(root)
            with TestClient(create_app(make_api_container(root_dir=root))) as client:
                status_response = client.get("/api/application-update")

                self.assertEqual(status_response.status_code, 200)
                self.assertEqual(status_response.json()["current_version"], "v0.3.9")
                self.assertEqual(status_response.json()["latest_version"], "v0.4.0")
                self.assertTrue(status_response.json()["update_available"])
                self.assertTrue(status_response.json()["can_apply"])

                with patch("backend.local.routes.settings.schedule_update", return_value=10) as schedule:
                    apply_response = client.post("/api/application-update/apply")

                self.assertEqual(apply_response.status_code, 200)
                self.assertEqual(apply_response.json(), {"target_version": "v0.4.0", "restart_after_seconds": 10})
                schedule.assert_called_once()


def _prepare_pack(root: Path) -> None:
    (root / "runtime").mkdir()
    (root / "runtime" / "python.exe").write_text("runtime", encoding="utf-8")
    (root / "VERSION").write_text("v0.3.9", encoding="utf-8")
    updater_dir = root / "updater"
    updater_dir.mkdir()
    (updater_dir / "apply_and_restart.py").write_text("", encoding="utf-8")
    (updater_dir / "installed.json").write_text(
        json.dumps({"variant": "cpu", "app_version": "v0.3.9"}),
        encoding="utf-8",
    )
    manifest_path = root / "manifest.json"
    manifest_path.write_text(
        json.dumps({
            "version": "v0.4.0",
            "app": {"version": "v0.4.0"},
            "deltas": {"cpu": {"v0.3.9": {"from": "v0.3.9", "to": "v0.4.0"}}},
        }),
        encoding="utf-8",
    )
    (updater_dir / "config.json").write_text(
        json.dumps({"manifest_url": str(manifest_path)}),
        encoding="utf-8",
    )


if __name__ == "__main__":
    unittest.main()
