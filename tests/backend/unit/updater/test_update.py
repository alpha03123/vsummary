from __future__ import annotations

import hashlib
from io import BytesIO
import json
import tempfile
import unittest
import zipfile
from pathlib import Path
from threading import Event
from unittest.mock import patch

from updater.update import (
    _candidate_locations,
    _compare_release_versions,
    _read_json_from_location,
    _release_notes,
    _recover_incomplete_transaction,
    apply_prepared_update,
    check_for_update,
    prepare_update,
    run_update,
)


class ReleaseVersionTests(unittest.TestCase):
    def test_orders_four_part_versions_and_prerelease_stages(self) -> None:
        ordered = [
            "v0.5.2-alpha.1",
            "v0.5.2-beta.1",
            "v0.5.2-rc.1",
            "v0.5.2",
            "v0.5.2-hotfix",
            "v0.5.2-hotfix.1",
            "v0.5.2.1-alpha",
            "v0.5.2.1-alpha.1",
            "v0.5.2.1-beta.1",
            "v0.5.2.1-rc.1",
            "v0.5.2.1",
            "v0.5.2.1-hotfix",
            "v0.5.2.1-hotfix.1",
            "v0.5.2.2-alpha.1",
            "v0.5.2.2",
            "v0.5.3-alpha.1",
            "v0.5.3",
        ]

        for earlier, later in zip(ordered, ordered[1:]):
            self.assertLess(_compare_release_versions(earlier, later), 0)

    def test_rejects_malformed_versions(self) -> None:
        for version in ("v0.5.2.0", "v0.5", "v0.5.2-preview.1"):
            with self.subTest(version=version), self.assertRaisesRegex(RuntimeError, "vMAJOR"):
                _compare_release_versions(version, "v0.5.2.1")


class ManifestTests(unittest.TestCase):
    origin = "https://github.com/example/demo/releases/latest/download/manifest.json"
    mirrors = ("https://one.example/", "https://two.example/")

    def test_history_is_exclusive_of_installed_inclusive_of_target_and_sorted_by_release_version(self) -> None:
        versions = ["v0.6.11", "v0.6.9", "v0.6.9.1", "v0.6.10", "v0.6.8"]
        manifest = {"release_notes": [{"version": value, "body": value} for value in versions]}
        notes = _release_notes(manifest, "v0.6.9", "v0.6.10")
        self.assertEqual([note["version"] for note in notes], ["v0.6.10", "v0.6.9.1"])
        current = _release_notes(manifest, "v0.6.10", "v0.6.10")
        self.assertEqual(current, [{"version": "v0.6.10", "body": "v0.6.10"}])

    def test_legacy_manifest_still_provides_the_releases_page_without_an_extra_request(self) -> None:
        with tempfile.TemporaryDirectory() as directory, patch(
            "urllib.request.urlopen", return_value=BytesIO(b'{"version":"v0.6.5"}')
        ) as request:
            root = Path(directory)
            (root / "updater").mkdir()
            (root / "VERSION").write_text("v0.6.5")
            (root / "updater/config.json").write_text('{"download_mirrors":[]}')
            result = check_for_update(root, self.origin, "cpu")
            self.assertEqual(result.release_notes, [])
            self.assertEqual(result.releases_url, "https://github.com/example/demo/releases")
            self.assertFalse(result.update_available)
            request.assert_called_once()

    def test_stale_mirror_cannot_hide_a_newer_release_even_when_origin_is_offline(self) -> None:
        def fetch(request, timeout):
            if request.full_url == self.origin:
                raise TimeoutError
            if request.full_url.startswith(self.mirrors[0]):
                return BytesIO(b'{"version":"v0.6.9"}')
            return BytesIO(b'{"app":{"version":"v0.6.10"},"full":{"gpu":{"url":"full.7z"}}}')

        with tempfile.TemporaryDirectory() as directory, patch("urllib.request.urlopen", side_effect=fetch):
            root = Path(directory)
            (root / "updater").mkdir()
            (root / "updater/installed.json").write_text('{"app_version":"v0.6.9","variant":"gpu"}')
            (root / "updater/config.json").write_text(json.dumps({
                "manifest_url": self.origin, "download_mirrors": self.mirrors,
            }))
            result = check_for_update(root)
            self.assertTrue(result.update_available)
            self.assertTrue(result.requires_full_package)
            self.assertEqual(result.target_version, "v0.6.10")
            self.assertEqual(result.full_package_url, "full.7z")

    def test_invalid_json_or_invalid_version_does_not_mask_origin(self) -> None:
        def fetch(request, timeout):
            if request.full_url == self.origin:
                return BytesIO(b'{"version":"v0.6.5"}')
            if request.full_url.startswith(self.mirrors[0]):
                return BytesIO(b'<html>error</html>')
            return BytesIO(b'{"app":{"version":"unknown"}}')

        with patch("urllib.request.urlopen", side_effect=fetch):
            manifest = _read_json_from_location(self.origin, mirrors=self.mirrors)
        self.assertEqual(manifest["version"], "v0.6.5")

    def test_mirror_cannot_override_healthy_origin_with_an_unpublished_version(self) -> None:
        def fetch(request, timeout):
            if request.full_url == self.origin:
                return BytesIO(b'{"version":"v0.6.5"}')
            return BytesIO(b'{"version":"v9.9.9"}')

        with patch("urllib.request.urlopen", side_effect=fetch):
            manifest = _read_json_from_location(self.origin, mirrors=self.mirrors)
        self.assertEqual(manifest["version"], "v0.6.5")

    def test_slow_mirror_does_not_extend_the_shared_deadline(self) -> None:
        release = Event()
        slow_finished = Event()

        def fetch(request, timeout):
            if request.full_url == self.origin:
                raise TimeoutError
            if request.full_url.startswith(self.mirrors[0]):
                release.wait(3)
                slow_finished.set()
                raise TimeoutError
            return BytesIO(b'{"version":"v0.6.5"}')

        try:
            with patch("updater.update.MANIFEST_TIMEOUT_SECONDS", 0.25), patch(
                "urllib.request.urlopen", side_effect=fetch
            ):
                manifest = _read_json_from_location(self.origin, mirrors=self.mirrors)
            self.assertFalse(slow_finished.is_set())
            self.assertEqual(manifest["version"], "v0.6.5")
        finally:
            release.set()


class UpdaterTests(unittest.TestCase):
    def test_prepare_refuses_missing_or_mismatched_delta_hash_before_staging(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "updater").mkdir()
            (root / "updater/installed.json").write_text('{"app_version":"v0.6.4","variant":"cpu"}')
            archive = root / "delta.zip"
            archive.write_bytes(b"unexpected data")
            manifest = root / "manifest.json"
            for sha in ("", "0" * 64):
                with self.subTest(sha=sha):
                    delta = {"from": "v0.6.4", "to": "v0.6.5", "url": str(archive), "sha256": sha}
                    manifest.write_text(json.dumps({"version": "v0.6.5", "deltas": {"cpu": {"v0.6.4": delta}}}))
                    with self.assertRaisesRegex(RuntimeError, "SHA256"):
                        prepare_update(root, str(manifest))
                    self.assertFalse((root / "updater/staging/prepared-update.json").exists())
                    self.assertFalse((root / "updater/downloads/delta.zip").exists())

    def test_check_finds_compatible_delta_without_changing_installation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "runtime").mkdir()
            (root / "runtime" / "python.exe").write_text("runtime", encoding="utf-8")
            (root / "VERSION").write_text("v0.0.1", encoding="utf-8")
            updater_dir = root / "updater"
            updater_dir.mkdir()
            (updater_dir / "installed.json").write_text(
                json.dumps({"variant": "cpu", "app_version": "v0.0.1"}),
                encoding="utf-8",
            )
            manifest_path = root / "manifest.json"
            manifest_path.write_text(
                json.dumps({
                    "version": "v0.0.2",
                    "app": {"version": "v0.0.2"},
                    "deltas": {"cpu": {"v0.0.1": {"from": "v0.0.1", "to": "v0.0.2"}}},
                }),
                encoding="utf-8",
            )
            (updater_dir / "config.json").write_text(
                json.dumps({"manifest_url": str(manifest_path)}),
                encoding="utf-8",
            )

            result = check_for_update(root)

            self.assertTrue(result.update_available)
            self.assertTrue(result.can_apply)
            self.assertFalse(result.requires_full_package)
            self.assertEqual(result.current_version, "v0.0.1")
            self.assertEqual(result.target_version, "v0.0.2")
            self.assertEqual(
                json.loads((updater_dir / "installed.json").read_text(encoding="utf-8"))["app_version"],
                "v0.0.1",
            )
    def test_same_manifest_versions_do_not_download_or_modify_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest = {
                "version": "v1",
                "app": {"version": "v1"},
                "runtime": {"cpu": {}},
            }
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            installed_path = root / "updater" / "installed.json"
            installed_path.parent.mkdir()
            installed_path.write_text(
                json.dumps({"variant": "cpu", "app_version": "v1"}),
                encoding="utf-8",
            )
            marker = root / "src" / "marker.txt"
            marker.parent.mkdir()
            marker.write_text("keep", encoding="utf-8")

            result = run_update(root=root, manifest_url=str(manifest_path), variant="cpu")

            self.assertFalse(result.changed)
            self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_missing_delta_requires_full_package_without_modifying_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "src").mkdir()
            (root / "src" / "old.py").write_text("old", encoding="utf-8")
            installed_path = root / "updater" / "installed.json"
            installed_path.parent.mkdir()
            installed_path.write_text(
                json.dumps(
                    {
                        "variant": "cpu",
                        "app_version": "v1",
                        "app_files": ["src/old.py"],
                    }
                ),
                encoding="utf-8",
            )

            manifest_path = _write_manifest(
                root,
                app_version="v2",
                full_url="https://example.test/vsummary-full-cpu-v1.7z",
            )

            result = run_update(root=root, manifest_url=str(manifest_path), variant="cpu")

            self.assertFalse(result.changed)
            self.assertTrue(result.requires_full_package)
            self.assertEqual((root / "src" / "old.py").read_text(encoding="utf-8"), "old")
            self.assertIn("No applicable delta", "\n".join(result.messages))
            installed = json.loads(installed_path.read_text(encoding="utf-8"))
            self.assertEqual(installed["app_version"], "v1")

    def test_applies_multiple_adjacent_deltas_to_reach_target_version(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "src").mkdir()
            (root / "src" / "old.py").write_text("old", encoding="utf-8")
            installed_path = root / "updater" / "installed.json"
            installed_path.parent.mkdir()
            installed_path.write_text(
                json.dumps({"variant": "cpu", "app_version": "v1", "app_files": ["src/old.py"]}),
                encoding="utf-8",
            )

            delta_one = root / "release" / "v1-to-v2.zip"
            _write_zip(
                delta_one,
                {
                    "src/old.py": "new",
                    "changes.json": json.dumps(_changes("v1", "v2", {"src/old.py": "new"})),
                },
            )
            delta_two = root / "release" / "v2-to-v3.zip"
            _write_zip(
                delta_two,
                {
                    "src/new.py": "latest",
                    "changes.json": json.dumps(_changes("v2", "v3", {"src/new.py": "latest"}, added=True)),
                },
            )
            manifest = {
                "version": "v3",
                "app": {"version": "v3"},
                "runtime": {"cpu": {}},
                "deltas": {
                    "cpu": {
                        "v1": {"from": "v1", "to": "v2", **_asset(delta_one)},
                        "v2": {"from": "v2", "to": "v3", **_asset(delta_two)},
                    }
                },
            }
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            result = run_update(root=root, manifest_url=str(manifest_path), variant="cpu")

            self.assertTrue(result.changed)
            self.assertTrue(result.app_updated)
            self.assertFalse(result.runtime_updated)
            self.assertEqual((root / "src" / "old.py").read_text(encoding="utf-8"), "new")
            self.assertEqual((root / "src" / "new.py").read_text(encoding="utf-8"), "latest")
            installed = json.loads(installed_path.read_text(encoding="utf-8"))
            self.assertEqual(installed["app_version"], "v3")

    def test_prepares_delta_without_mutation_then_applies_afterward(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "src" / "value.py"
            target.parent.mkdir()
            target.write_text("before", encoding="utf-8")
            installed_path = root / "updater" / "installed.json"
            installed_path.parent.mkdir()
            installed_path.write_text(json.dumps({"variant": "cpu", "app_version": "v0.1.0"}), encoding="utf-8")
            delta = root / "release" / "v0.1.0-to-v0.2.0.zip"
            _write_zip(
                delta,
                {
                    "src/value.py": "after",
                    "changes.json": json.dumps(_changes("v0.1.0", "v0.2.0", {"src/value.py": "after"})),
                },
            )
            manifest_path = root / "manifest.json"
            manifest_path.write_text(
                json.dumps({
                    "version": "v0.2.0",
                    "app": {"version": "v0.2.0"},
                    "deltas": {"cpu": {"v0.1.0": {"from": "v0.1.0", "to": "v0.2.0", **_asset(delta)}}},
                }),
                encoding="utf-8",
            )
            (root / "updater" / "config.json").write_text(json.dumps({"manifest_url": str(manifest_path)}), encoding="utf-8")

            prepared = prepare_update(root=root)

            self.assertEqual(prepared.target_version, "v0.2.0")
            self.assertEqual(target.read_text(encoding="utf-8"), "before")
            self.assertTrue((root / "updater" / "staging" / "prepared-update.json").is_file())

            result = apply_prepared_update(root)

            self.assertTrue(result.changed)
            self.assertEqual(target.read_text(encoding="utf-8"), "after")
            self.assertEqual(json.loads(installed_path.read_text(encoding="utf-8"))["app_version"], "v0.2.0")

    def test_runtime_delta_requires_full_package(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "runtime").mkdir()
            (root / "runtime" / "python.exe").write_text("old", encoding="utf-8")
            installed_path = root / "updater" / "installed.json"
            installed_path.parent.mkdir()
            installed_path.write_text(json.dumps({"variant": "cpu", "app_version": "v1"}), encoding="utf-8")
            delta = root / "release" / "v1-to-v2-runtime.zip"
            _write_zip(
                delta,
                {
                    "runtime/python.exe": "new",
                    "changes.json": json.dumps(_changes("v1", "v2", {"runtime/python.exe": "new"})),
                },
            )
            manifest = {
                "version": "v2",
                "app": {"version": "v2"},
                "runtime": {"cpu": {}},
                "deltas": {
                    "cpu": {
                        "v1": {"from": "v1", "to": "v2", "runtime": True, **_asset(delta)},
                    }
                },
            }
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            result = run_update(root=root, manifest_url=str(manifest_path), variant="cpu")

            self.assertFalse(result.changed)
            self.assertTrue(result.requires_full_package)
            self.assertEqual((root / "runtime" / "python.exe").read_text(encoding="utf-8"), "old")
            self.assertIn("Runtime changed", "\n".join(result.messages))

    def test_delta_failure_rolls_back_all_modified_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "src").mkdir()
            (root / "src" / "first.py").write_text("old-first", encoding="utf-8")
            (root / "src" / "second.py").write_text("old-second", encoding="utf-8")
            installed_path = root / "updater" / "installed.json"
            installed_path.parent.mkdir()
            installed_path.write_text(json.dumps({"variant": "cpu", "app_version": "v1"}), encoding="utf-8")
            delta = root / "release" / "v1-to-v2.zip"
            _write_zip(
                delta,
                {
                    "src/first.py": "new-first",
                    "src/second.py": "new-second",
                    "changes.json": json.dumps(
                        _changes("v1", "v2", {"src/first.py": "new-first", "src/second.py": "new-second"})
                    ),
                },
            )
            manifest = {
                "version": "v2",
                "app": {"version": "v2"},
                "deltas": {"cpu": {"v1": {"from": "v1", "to": "v2", **_asset(delta)}}},
            }
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            original_copy = __import__("shutil").copy2
            copied_targets: list[Path] = []

            def fail_second_target(source: str | Path, destination: str | Path, *args: object, **kwargs: object) -> str:
                target = Path(destination)
                if target.parent.samefile(root / "src"):
                    copied_targets.append(target)
                    if len(copied_targets) == 2:
                        raise OSError("simulated write failure")
                return original_copy(source, destination, *args, **kwargs)

            with patch("updater.update.shutil.copy2", side_effect=fail_second_target):
                with self.assertRaises(OSError):
                    run_update(root=root, manifest_url=str(manifest_path), variant="cpu")

            self.assertEqual((root / "src" / "first.py").read_text(encoding="utf-8"), "old-first")
            self.assertEqual((root / "src" / "second.py").read_text(encoding="utf-8"), "old-second")
            self.assertFalse((root / "updater" / "transaction").exists())
            self.assertEqual(json.loads(installed_path.read_text(encoding="utf-8"))["app_version"], "v1")

    def test_startup_recovers_interrupted_delta_transaction(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            target = root / "src" / "value.py"
            target.parent.mkdir()
            target.write_text("partial-new", encoding="utf-8")
            backup = root / "updater" / "transaction" / "backup" / "src" / "value.py"
            backup.parent.mkdir(parents=True)
            backup.write_text("old", encoding="utf-8")
            installed = root / "updater" / "installed.json"
            installed.write_text(json.dumps({"app_version": "v2"}), encoding="utf-8")
            (root / "updater" / "transaction" / "transaction.json").write_text(
                json.dumps({"state": "applying", "installed": {"app_version": "v1"}, "backups": ["src/value.py"], "created": []}),
                encoding="utf-8",
            )

            _recover_incomplete_transaction(root)

            self.assertEqual(target.read_text(encoding="utf-8"), "old")
            self.assertEqual(json.loads(installed.read_text(encoding="utf-8"))["app_version"], "v1")
            self.assertFalse((root / "updater" / "transaction").exists())

    def test_github_download_candidates_fall_back_to_origin(self) -> None:
        original = "https://github.com/alpha03123/vsummary/releases/download/v1/full.7z"

        candidates = _candidate_locations(original, ("https://mirror-one.example/", "https://mirror-two.example/"))

        self.assertEqual(candidates, (
            "https://mirror-one.example/" + original,
            "https://mirror-two.example/" + original,
            original,
        ))

    def test_reads_bom_prefixed_packaging_json_files(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            manifest = {
                "version": "v1",
                "app": {"version": "v1"},
                "runtime": {"gpu": {}},
            }
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8-sig")
            installed_path = root / "updater" / "installed.json"
            installed_path.parent.mkdir()
            installed_path.write_text(
                json.dumps({"variant": "gpu", "app_version": "v1"}),
                encoding="utf-8-sig",
            )

            result = run_update(root=root, manifest_url=str(manifest_path))

            self.assertFalse(result.changed)
            self.assertIn("App is already up to date.", result.messages)

    def test_infers_variant_from_bom_prefixed_runtime_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            (root / "RUNTIME").write_text("gpu", encoding="utf-8-sig")
            config_path = root / "updater" / "config.json"
            config_path.parent.mkdir()
            installed_path = root / "updater" / "installed.json"
            installed_path.write_text(
                json.dumps({"app_version": "v1"}),
                encoding="utf-8",
            )
            manifest = {
                "version": "v1",
                "app": {"version": "v1"},
                "runtime": {"gpu": {}},
            }
            manifest_path = root / "manifest.json"
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            config_path.write_text(json.dumps({"manifest_url": str(manifest_path)}), encoding="utf-8")

            result = run_update(root=root)

            self.assertFalse(result.changed)
            self.assertIn("Runtime was retained.", result.messages)


def _write_manifest(
    root: Path,
    *,
    app_version: str = "v1",
    full_url: str = "unused",
) -> Path:
    manifest = {
        "version": app_version,
        "app": {"version": app_version},
        "runtime": {"cpu": {}},
        "full": {"cpu": {"url": full_url}},
    }
    manifest_path = root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    return manifest_path


def _write_zip(path: Path, files: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for name, content in files.items():
            archive.writestr(name, content)


def _asset(path: Path) -> dict[str, object]:
    content = path.read_bytes()
    return {
        "url": str(path),
        "sha256": hashlib.sha256(content).hexdigest(),
        "size": len(content),
    }


def _changes(from_version: str, to_version: str, files: dict[str, str], *, added: bool = False) -> dict[str, object]:
    paths = sorted(files)
    return {
        "from": from_version,
        "to": to_version,
        "added": paths if added else [],
        "modified": [] if added else paths,
        "deleted": [],
        "files": {path: hashlib.sha256(content.encode("utf-8")).hexdigest() for path, content in files.items()},
    }


if __name__ == "__main__":
    unittest.main()
