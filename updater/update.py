from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
from http.client import HTTPException
import json
import shutil
import sys
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
import re
from typing import Any


INSTALLED_PATH = Path("updater") / "installed.json"
CONFIG_PATH = Path("updater") / "config.json"
DOWNLOADS_DIR = Path("updater") / "downloads"
STAGING_DIR = Path("updater") / "staging"
PREPARED_UPDATE_PATH = STAGING_DIR / "prepared-update.json"
APP_FILES_PATH = Path("updater") / "app-files.json"
TRANSACTION_DIR = Path("updater") / "transaction"
TRANSACTION_PATH = TRANSACTION_DIR / "transaction.json"
PROTECTED_FILES = {
    ".env",
    "config/settings.toml",
    "updater/config.json",
    "updater/installed.json",
}
PROTECTED_PREFIXES = ("workspace/", "videos/", "data/")
DEFAULT_GITHUB_MIRRORS = (
    "https://ghfast.top/",
    "https://gh-proxy.com/",
)
MANIFEST_TIMEOUT_SECONDS = 12
GITHUB_HOSTS = {"github.com", "api.github.com", "raw.githubusercontent.com", "objects.githubusercontent.com"}
RELEASE_VERSION_PATTERN = re.compile(
    r"^v(?P<major>0|[1-9][0-9]*)\.(?P<minor>0|[1-9][0-9]*)\.(?P<patch>0|[1-9][0-9]*)"
    r"(?:\.(?P<hotfix>[1-9][0-9]*))?"
    r"(?:-(?P<stage>alpha|beta|rc|hotfix)(?:\.(?P<stage_number>0|[1-9][0-9]*))?)?$"
)


@dataclass(frozen=True)
class UpdateResult:
    changed: bool
    app_updated: bool = False
    runtime_updated: bool = False
    requires_full_package: bool = False
    messages: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class UpdateCheckResult:
    """已安装 Pack 与远端发布 manifest 的比较结果。"""

    current_version: str
    target_version: str
    variant: str
    update_available: bool
    can_apply: bool
    requires_full_package: bool
    full_package_url: str | None
    releases_url: str | None
    release_notes: list[dict[str, str]]
    messages: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class PreparedUpdate:
    target_version: str
    variant: str


def _release_notes(manifest: dict[str, Any], current: str, target: str) -> list[dict[str, str]]:
    """Use the same ordering as updates, including four-part hotfix versions."""
    notes = manifest.get("release_notes", [])
    if not isinstance(notes, list):
        return []
    start, end = _parse_release_version(current), _parse_release_version(target)
    selected = {}
    for note in notes:
        if not isinstance(note, dict):
            continue
        version, body = note.get("version"), note.get("body")
        if not isinstance(version, str) or not RELEASE_VERSION_PATTERN.fullmatch(version):
            continue
        if not isinstance(body, str) or not body.strip():
            continue
        key = _parse_release_version(version)
        if start < key <= end or (end <= start and key == start):
            selected[key] = {"version": version, "body": body}
    return [selected[key] for key in sorted(selected, reverse=True)]


def _releases_url(location: str) -> str | None:
    parsed = urllib.parse.urlsplit(location)
    base, separator, _ = parsed.path.partition("/releases/")
    if parsed.scheme == "https" and parsed.hostname == "github.com" and separator:
        return f"https://github.com{base}/releases"
    return None


def check_for_update(root: Path, manifest_url: str | None = None, variant: str | None = None) -> UpdateCheckResult:
    """检查 Pack 更新，不下载或修改任何安装文件。"""
    root = root.resolve()
    installed = _read_json(root / INSTALLED_PATH, default={})
    config = _read_json(root / CONFIG_PATH, default={})
    selected_variant = variant or installed.get("variant") or config.get("variant") or _infer_variant(root)
    if selected_variant not in {"cpu", "gpu"}:
        raise RuntimeError("Cannot determine package variant. Pass --variant cpu or --variant gpu.")

    resolved_manifest_url = manifest_url or config.get("manifest_url")
    if not resolved_manifest_url:
        raise RuntimeError("Manifest URL is not configured. Pass --manifest or set updater/config.json.")

    current_version = str(installed.get("app_version") or _read_version_file(root) or "")
    if not current_version:
        raise RuntimeError("Installed package version is missing.")

    manifest = _read_json_from_location(
        str(resolved_manifest_url),
        mirrors=_resolve_download_mirrors(config),
    )
    target_version = str((manifest.get("app") or {}).get("version") or manifest.get("version") or "")
    if not target_version:
        raise RuntimeError("Update manifest does not contain an app version.")

    available = _compare_release_versions(current_version, target_version) < 0
    can_apply = False
    full_package_url = None
    message = "Already on the latest available version."
    if available:
        full = (manifest.get("full") or {}).get(selected_variant) or {}
        full_package_url = str(full.get("url") or "") or None
        delta_chain = _find_delta_chain(
            manifest.get("deltas"),
            variant=selected_variant,
            current_version=current_version,
            target_version=target_version,
        )
        if not delta_chain:
            message = "No compatible delta update is available."
        elif any(delta.get("runtime") for delta in delta_chain):
            message = "Runtime changed; download and reinstall the full package."
        else:
            can_apply = True
            message = "A compatible delta update is available."

    return UpdateCheckResult(
        current_version=current_version,
        target_version=target_version,
        variant=selected_variant,
        update_available=available,
        can_apply=can_apply,
        requires_full_package=available and not can_apply,
        full_package_url=full_package_url,
        releases_url=_releases_url(str(resolved_manifest_url)),
        release_notes=_release_notes(manifest, current_version, target_version),
        messages=[message],
    )


def run_update(root: Path, manifest_url: str | None = None, variant: str | None = None) -> UpdateResult:
    root = root.resolve()
    _recover_incomplete_transaction(root)
    installed = _read_json(root / INSTALLED_PATH, default={})
    config = _read_json(root / CONFIG_PATH, default={})
    selected_variant = variant or installed.get("variant") or config.get("variant")
    if not selected_variant:
        selected_variant = _infer_variant(root)
    if not selected_variant:
        raise RuntimeError("Cannot determine package variant. Pass --variant cpu or --variant gpu.")

    resolved_manifest_url = manifest_url or config.get("manifest_url")
    if not resolved_manifest_url:
        raise RuntimeError("Manifest URL is not configured. Pass --manifest or set updater/config.json.")

    mirrors = _resolve_download_mirrors(config)
    manifest = _read_json_from_location(resolved_manifest_url, mirrors=mirrors)
    messages: list[str] = []
    app_updated = False
    runtime_updated = False

    app = manifest.get("app") or {}
    target_version = str(app.get("version") or manifest.get("version") or "")
    app_needs_update = target_version and target_version != installed.get("app_version")
    if app_needs_update:
        delta_chain = _find_delta_chain(
            manifest.get("deltas"),
            variant=selected_variant,
            current_version=str(installed.get("app_version") or ""),
            target_version=target_version,
        )
        if delta_chain:
            if any(bool(delta.get("runtime")) for delta in delta_chain):
                full = ((manifest.get("full") or {}).get(selected_variant)) or {}
                full_url = full.get("url") or "the latest full package"
                messages.append(f"Runtime changed. Download and reinstall the full package: {full_url}")
                return UpdateResult(changed=False, requires_full_package=True, messages=messages)
            prepared_deltas = _prepare_delta_chain(root, delta_chain, mirrors)
            _apply_delta_transaction(root, prepared_deltas, installed, selected_variant)
            installed["app_version"] = target_version
            installed["app_files"] = _read_app_files(root)
            installed["variant"] = selected_variant
            _write_json(root / INSTALLED_PATH, installed)
            _commit_transaction(root)
            app_updated = True
            messages.append("Delta update complete.")
            messages.append("Runtime was retained.")
            return UpdateResult(
                changed=True,
                app_updated=True,
                runtime_updated=False,
                messages=messages,
            )
        full = ((manifest.get("full") or {}).get(selected_variant)) or {}
        full_url = full.get("url") or "the latest full package"
        messages.append(
            f"No applicable delta is available for {installed.get('app_version', 'unknown')} -> {target_version}. "
            f"Download and reinstall the full package: {full_url}"
        )
        return UpdateResult(changed=False, requires_full_package=True, messages=messages)
    else:
        messages.append("App is already up to date.")

    messages.append("Runtime was retained.")

    installed["variant"] = selected_variant
    if app_updated or runtime_updated:
        _write_json(root / INSTALLED_PATH, installed)
        messages.append("Update complete.")
    else:
        messages.append("Already on the latest available version.")

    return UpdateResult(
        changed=app_updated or runtime_updated,
        app_updated=app_updated,
        runtime_updated=runtime_updated,
        messages=messages,
    )


def prepare_update(root: Path, manifest_url: str | None = None, variant: str | None = None) -> PreparedUpdate:
    """下载并校验 delta，但不修改正在运行的应用文件。"""
    root = root.resolve()
    _recover_incomplete_transaction(root)
    installed = _read_json(root / INSTALLED_PATH, default={})
    config = _read_json(root / CONFIG_PATH, default={})
    selected_variant = variant or installed.get("variant") or config.get("variant") or _infer_variant(root)
    if selected_variant not in {"cpu", "gpu"}:
        raise RuntimeError("Cannot determine package variant. Pass --variant cpu or --variant gpu.")

    resolved_manifest_url = manifest_url or config.get("manifest_url")
    if not resolved_manifest_url:
        raise RuntimeError("Manifest URL is not configured. Pass --manifest or set updater/config.json.")

    manifest = _read_json_from_location(str(resolved_manifest_url), mirrors=_resolve_download_mirrors(config))
    target_version = str((manifest.get("app") or {}).get("version") or manifest.get("version") or "")
    current_version = str(installed.get("app_version") or _read_version_file(root) or "")
    if not target_version or not current_version:
        raise RuntimeError("Update version metadata is missing.")
    if _compare_release_versions(current_version, target_version) >= 0:
        raise RuntimeError("Already on the latest available version.")

    delta_chain = _find_delta_chain(
        manifest.get("deltas"),
        variant=selected_variant,
        current_version=current_version,
        target_version=target_version,
    )
    if not delta_chain:
        raise RuntimeError("No compatible delta update is available.")
    if any(bool(delta.get("runtime")) for delta in delta_chain):
        raise RuntimeError("Runtime changed; download and reinstall the full package.")

    prepared_deltas = _prepare_delta_chain(root, delta_chain, _resolve_download_mirrors(config))
    stages = []
    for stage, changes in prepared_deltas:
        stages.append({
            "path": str(stage.relative_to(root)).replace("\\", "/"),
            "from": changes["from"],
            "to": changes["to"],
        })
    _write_json(root / PREPARED_UPDATE_PATH, {
        "current_version": current_version,
        "target_version": target_version,
        "variant": selected_variant,
        "stages": stages,
    })
    return PreparedUpdate(target_version=target_version, variant=selected_variant)


def apply_prepared_update(root: Path) -> UpdateResult:
    """应用已经下载并校验过的 delta，供旧进程退出后的更新器调用。"""
    root = root.resolve()
    plan = _read_json(root / PREPARED_UPDATE_PATH, default=None)
    if not isinstance(plan, dict):
        raise RuntimeError("Prepared update is missing.")
    installed = _read_json(root / INSTALLED_PATH, default={})
    current_version = str(installed.get("app_version") or "")
    if current_version != plan.get("current_version"):
        raise RuntimeError("Prepared update no longer matches the installed version.")

    prepared_deltas = []
    for stage_info in plan.get("stages", []):
        if not isinstance(stage_info, dict):
            raise RuntimeError("Prepared update contains an invalid stage.")
        stage = root / str(stage_info.get("path") or "")
        changes = _read_delta_changes(stage, str(stage_info.get("from") or ""), str(stage_info.get("to") or ""))
        _validate_delta_payload(stage, changes)
        prepared_deltas.append((stage, changes))
    if not prepared_deltas:
        raise RuntimeError("Prepared update contains no delta files.")

    variant = str(plan.get("variant") or "")
    _apply_delta_transaction(root, prepared_deltas, installed, variant)
    installed["app_version"] = str(plan["target_version"])
    installed["app_files"] = _read_app_files(root)
    installed["variant"] = variant
    _write_json(root / INSTALLED_PATH, installed)
    _commit_transaction(root)
    shutil.rmtree(root / STAGING_DIR, ignore_errors=True)
    return UpdateResult(changed=True, app_updated=True, messages=["Delta update complete.", "Runtime was retained."])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Update packaged vsummary installation.")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--manifest", default=None)
    parser.add_argument("--variant", choices=("cpu", "gpu"), default=None)
    args = parser.parse_args(argv)

    try:
        result = run_update(root=args.root, manifest_url=args.manifest, variant=args.variant)
    except Exception as exc:
        print(f"Update failed: {exc}", file=sys.stderr)
        return 1

    for message in result.messages:
        print(message)
    if result.requires_full_package:
        return 2
    return 0


def _read_json(path: Path, *, default: Any) -> Any:
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _read_version_file(root: Path) -> str:
    path = root / "VERSION"
    if not path.is_file():
        return ""
    return path.read_text(encoding="utf-8-sig").strip()


def _compare_release_versions(current: str, target: str) -> int:
    """Compare stable and prerelease Pack versions without relying on release dates."""

    current_parts = _parse_release_version(current)
    target_parts = _parse_release_version(target)
    return (current_parts > target_parts) - (current_parts < target_parts)


def _parse_release_version(value: str) -> tuple[int, int, int, int, int, int]:
    """Parse ``vMAJOR.MINOR.PATCH[.HOTFIX][-STAGE[.N]]`` for update ordering."""

    match = RELEASE_VERSION_PATTERN.fullmatch(value)
    if match is None:
        raise RuntimeError(
            "Pack update requires vMAJOR.MINOR.PATCH[.HOTFIX][-alpha[.N]|-beta[.N]|-rc[.N]|-hotfix[.N]] release versions."
        )
    stage_rank = {"alpha": 0, "beta": 1, "rc": 2, None: 3, "hotfix": 4}[match.group("stage")]
    stage_number = int(match.group("stage_number")) if match.group("stage_number") is not None else -1
    return (
        int(match.group("major")),
        int(match.group("minor")),
        int(match.group("patch")),
        int(match.group("hotfix") or 0),
        stage_rank,
        stage_number,
    )


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


class ManifestError(RuntimeError):
    """No usable release manifest could be retrieved."""


def _fetch_manifest(url: str) -> dict[str, Any]:
    request = urllib.request.Request(url, headers={"Cache-Control": "no-cache"})
    with urllib.request.urlopen(request, timeout=MANIFEST_TIMEOUT_SECONDS) as response:
        manifest = json.loads(response.read().decode("utf-8-sig"))
    if not isinstance(manifest, dict) or not isinstance(manifest.get("app", {}), dict):
        raise ValueError("Invalid update manifest")
    for key in ("full", "deltas"):
        entries = manifest.get(key, {})
        if not isinstance(entries, dict) or any(not isinstance(item, dict) for item in entries.values()):
            raise ValueError(f"Invalid manifest field: {key}")
    return manifest


def _read_json_from_location(location: str, *, mirrors: tuple[str, ...] = ()) -> dict[str, Any]:
    parsed = urllib.parse.urlparse(location)
    if parsed.scheme == "file":
        with urllib.request.urlopen(location) as response:
            return json.loads(response.read().decode("utf-8-sig"))
    if parsed.scheme not in ("http", "https"):
        return json.loads(Path(location).read_text(encoding="utf-8-sig"))

    # The release origin is authoritative. If unreachable, compare all
    # usable mirrors within the same deadline instead of trusting the fastest.
    candidates = reversed(_candidate_locations(location, mirrors))
    pool = ThreadPoolExecutor(max_workers=4)
    valid = []
    errors = []
    try:
        requests = {pool.submit(_fetch_manifest, url): url for url in candidates}
        for future in as_completed(requests, timeout=MANIFEST_TIMEOUT_SECONDS):
            url = requests[future]
            try:
                manifest = future.result()
                version = manifest.get("app", {}).get("version") or manifest.get("version")
                order = _parse_release_version(str(version))
            except (OSError, HTTPException, ValueError, RuntimeError) as error:
                errors.append(f"{urllib.parse.urlparse(url).hostname}: {error}")
                continue
            if url == location:
                return manifest
            valid.append((order, manifest))
    except TimeoutError:
        errors.append("Manifest deadline exceeded")
    finally:
        # The executor context manager would wait again for slow DNS/redirects.
        pool.shutdown(wait=False, cancel_futures=True)
    if not valid:
        raise ManifestError("Unable to download update manifest: " + "; ".join(errors))
    return max(valid, key=lambda entry: entry[0])[1]


def _download_asset(root: Path, asset: dict[str, Any], *, mirrors: tuple[str, ...] = ()) -> Path:
    url = str(asset.get("url") or "")
    if not url:
        raise RuntimeError("Asset URL is missing.")
    expected_sha = str(asset.get("sha256") or "").lower()
    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
        raise RuntimeError("Missing or invalid asset SHA256.")
    file_name = str(asset.get("name") or Path(urllib.parse.urlparse(url).path).name)
    if not file_name:
        raise RuntimeError(f"Cannot determine asset file name from URL: {url}")

    target = root / DOWNLOADS_DIR / file_name
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file() and _sha256(target) == expected_sha:
        return target

    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https", "file"):
        shutil.copy2(Path(url), target)
        return _validate_download(target, expected_sha, file_name)

    errors: list[str] = []
    for candidate in _candidate_locations(url, mirrors):
        try:
            with urllib.request.urlopen(candidate, timeout=60) as response, target.open("wb") as output:
                shutil.copyfileobj(response, output)
            return _validate_download(target, expected_sha, file_name)
        except Exception as error:
            target.unlink(missing_ok=True)
            errors.append(f"{candidate}: {error}")
    raise RuntimeError(f"Unable to download {file_name}: " + "; ".join(errors))


def _validate_download(target: Path, expected_sha: str, file_name: str) -> Path:
    actual_sha = _sha256(target)
    if actual_sha != expected_sha:
        target.unlink(missing_ok=True)
        raise RuntimeError(f"SHA256 mismatch for {file_name}: expected {expected_sha}, got {actual_sha}")
    return target


def _resolve_download_mirrors(config: Any) -> tuple[str, ...]:
    configured = config.get("download_mirrors") if isinstance(config, dict) else None
    candidates = configured if isinstance(configured, list) else DEFAULT_GITHUB_MIRRORS
    mirrors: list[str] = []
    for value in candidates:
        prefix = str(value).strip()
        parsed = urllib.parse.urlparse(prefix)
        if parsed.scheme != "https" or not parsed.netloc:
            continue
        normalized = prefix.rstrip("/") + "/"
        if normalized not in mirrors:
            mirrors.append(normalized)
    return tuple(mirrors)


def _candidate_locations(location: str, mirrors: tuple[str, ...]) -> tuple[str, ...]:
    parsed = urllib.parse.urlparse(location)
    if parsed.scheme != "https" or parsed.hostname not in GITHUB_HOSTS:
        return (location,)
    return tuple(prefix + location for prefix in mirrors) + (location,)


def _prepare_delta_chain(
    root: Path,
    delta_chain: list[dict[str, Any]],
    mirrors: tuple[str, ...],
) -> list[tuple[Path, dict[str, Any]]]:
    staging = root / STAGING_DIR / "delta"
    _reset_dir(staging)
    prepared: list[tuple[Path, dict[str, Any]]] = []
    for index, delta in enumerate(delta_chain):
        from_version = str(delta.get("from") or "")
        to_version = str(delta.get("to") or "")
        stage = staging / str(index)
        _extract_zip(_download_asset(root, delta, mirrors=mirrors), stage)
        changes = _read_delta_changes(stage, from_version, to_version)
        _validate_delta_payload(stage, changes)
        prepared.append((stage, changes))
    return prepared


def _apply_delta_transaction(
    root: Path,
    prepared_deltas: list[tuple[Path, dict[str, Any]]],
    installed: dict[str, Any],
    variant: str,
) -> None:
    transaction_dir = root / TRANSACTION_DIR
    _reset_dir(transaction_dir)
    transaction = {
        "state": "applying",
        "installed": installed,
        "variant": variant,
        "backups": [],
        "created": [],
    }
    _write_json(root / TRANSACTION_PATH, transaction)
    try:
        for stage, changes in prepared_deltas:
            for raw_path in changes.get("deleted", []):
                relative_path = _validate_delta_path(raw_path)
                _backup_for_mutation(root, transaction, relative_path)
                _remove_file(root, relative_path)
            for relative_path in [*changes["added"], *changes["modified"]]:
                normalized_path = _validate_delta_path(relative_path)
                _backup_for_mutation(root, transaction, normalized_path)
                target = root / normalized_path
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(stage / normalized_path, target)
    except Exception:
        _rollback_transaction(root)
        raise


def _backup_for_mutation(root: Path, transaction: dict[str, Any], relative_path: str) -> None:
    target = root / relative_path
    backups = set(transaction["backups"])
    created = set(transaction["created"])
    if relative_path in backups or relative_path in created:
        return
    if target.is_file():
        backup = root / TRANSACTION_DIR / "backup" / relative_path
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(target, backup)
        transaction["backups"].append(relative_path)
    else:
        transaction["created"].append(relative_path)
    _write_json(root / TRANSACTION_PATH, transaction)


def _commit_transaction(root: Path) -> None:
    transaction = _read_json(root / TRANSACTION_PATH, default={})
    if isinstance(transaction, dict):
        transaction["state"] = "committed"
        _write_json(root / TRANSACTION_PATH, transaction)
    shutil.rmtree(root / TRANSACTION_DIR, ignore_errors=True)


def _recover_incomplete_transaction(root: Path) -> None:
    transaction = _read_json(root / TRANSACTION_PATH, default=None)
    if not isinstance(transaction, dict):
        return
    if transaction.get("state") != "committed":
        _rollback_transaction(root)
    else:
        shutil.rmtree(root / TRANSACTION_DIR, ignore_errors=True)


def _rollback_transaction(root: Path) -> None:
    transaction = _read_json(root / TRANSACTION_PATH, default={})
    if not isinstance(transaction, dict):
        return
    for relative_path in reversed([str(path) for path in transaction.get("created", [])]):
        _remove_file(root, relative_path)
    for relative_path in reversed([str(path) for path in transaction.get("backups", [])]):
        backup = root / TRANSACTION_DIR / "backup" / relative_path
        if backup.is_file():
            target = root / relative_path
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(backup, target)
    original_installed = transaction.get("installed")
    if isinstance(original_installed, dict):
        _write_json(root / INSTALLED_PATH, original_installed)
    shutil.rmtree(root / TRANSACTION_DIR, ignore_errors=True)


def _read_delta_changes(stage: Path, expected_from: str, expected_to: str) -> dict[str, Any]:
    changes = _read_json(stage / "changes.json", default=None)
    if not isinstance(changes, dict):
        raise RuntimeError("Delta package is missing changes.json.")
    if changes.get("from") != expected_from or changes.get("to") != expected_to:
        raise RuntimeError(
            "Delta base/target mismatch: "
            f"expected {expected_from} -> {expected_to}, "
            f"got {changes.get('from')} -> {changes.get('to')}"
        )
    return changes


def _is_protected_path(relative_path: str) -> bool:
    return relative_path in PROTECTED_FILES or any(relative_path.startswith(prefix) for prefix in PROTECTED_PREFIXES)


def _validate_delta_payload(stage: Path, changes: dict[str, Any]) -> None:
    added = [_validate_delta_path(path) for path in changes.get("added", [])]
    modified = [_validate_delta_path(path) for path in changes.get("modified", [])]
    deleted = [_validate_delta_path(path) for path in changes.get("deleted", [])]
    if any(_is_protected_path(path) for path in [*added, *modified, *deleted]):
        raise RuntimeError("Delta package attempts to modify protected user data.")
    files = changes.get("files")
    if not isinstance(files, dict):
        raise RuntimeError("Delta package is missing file hashes.")
    expected_paths = set([*added, *modified])
    if set(files) != expected_paths:
        raise RuntimeError("Delta file hash list does not match changed files.")
    for relative_path in expected_paths:
        source = stage / relative_path
        expected_hash = str(files.get(relative_path) or "").lower()
        if not source.is_file() or len(expected_hash) != 64 or _sha256(source) != expected_hash:
            raise RuntimeError(f"Delta payload checksum failed: {relative_path}")


def _remove_file(root: Path, relative_path: str) -> None:
    target = root / relative_path
    if target.is_file():
        target.unlink()
        _remove_empty_parents(target.parent, root)


def _extract_zip(archive_path: Path, destination: Path) -> None:
    with zipfile.ZipFile(archive_path) as archive:
        for member in archive.infolist():
            target = (destination / member.filename).resolve()
            if not _is_within(target, destination.resolve()):
                raise RuntimeError(f"Unsafe archive member path: {member.filename}")
            archive.extract(member, destination)


def _validate_delta_path(value: Any) -> str:
    relative_path = str(value).replace("\\", "/")
    if not relative_path or relative_path.startswith("/") or relative_path == "changes.json":
        raise RuntimeError(f"Invalid delta path: {value}")
    candidate = Path(relative_path)
    if any(part in ("", ".", "..") for part in candidate.parts):
        raise RuntimeError(f"Invalid delta path: {value}")
    return relative_path


def _find_delta_chain(
    deltas: Any,
    *,
    variant: str,
    current_version: str,
    target_version: str,
) -> list[dict[str, Any]] | None:
    if not current_version or not target_version or current_version == target_version:
        return None
    variant_deltas = deltas.get(variant) if isinstance(deltas, dict) else None
    if not isinstance(variant_deltas, dict):
        return None

    chain: list[dict[str, Any]] = []
    version = current_version
    seen: set[str] = set()
    for _ in range(100):
        if version == target_version:
            return chain
        if version in seen:
            return None
        seen.add(version)
        raw_delta = variant_deltas.get(version)
        if not isinstance(raw_delta, dict):
            return None
        from_version = str(raw_delta.get("from") or version)
        to_version = str(raw_delta.get("to") or "")
        if from_version != version or not to_version:
            return None
        chain.append(raw_delta)
        version = to_version
    return None


def _remove_app_file(root: Path, relative_path: str) -> None:
    normalized = relative_path.replace("\\", "/")
    if normalized in PROTECTED_FILES or normalized.startswith(PROTECTED_PREFIXES):
        return
    target = (root / normalized).resolve()
    if not _is_within(target, root.resolve()):
        raise RuntimeError(f"Refusing to remove path outside install root: {relative_path}")
    if target.is_file():
        target.unlink()
        _remove_empty_parents(target.parent, root)


def _remove_empty_parents(path: Path, root: Path) -> None:
    current = path
    while current != root and _is_within(current.resolve(), root.resolve()):
        try:
            current.rmdir()
        except OSError:
            return
        current = current.parent


def _read_app_files(root: Path) -> list[str]:
    payload = _read_json(root / APP_FILES_PATH, default={})
    files = payload.get("files", []) if isinstance(payload, dict) else []
    return [str(item).replace("\\", "/") for item in files]


def _reset_dir(path: Path) -> None:
    if path.exists():
        shutil.rmtree(path)
    path.mkdir(parents=True, exist_ok=True)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _infer_variant(root: Path) -> str:
    runtime_path = root / "RUNTIME"
    if runtime_path.is_file():
        runtime = runtime_path.read_text(encoding="utf-8-sig").strip()
        if runtime == "cpu":
            return "cpu"
        if runtime == "gpu":
            return "gpu"
    return ""


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


if __name__ == "__main__":
    raise SystemExit(main())
