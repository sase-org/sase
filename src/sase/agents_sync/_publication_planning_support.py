"""Manifest guards and payload accounting shared by full and targeted planning."""

from __future__ import annotations

import os
from pathlib import Path

from sase._git_remote import github_commit_url
from sase.agents_sync._publication_planning_cache import SnapshotKey
from sase.agents_sync.io import AgentsSyncFormatError, AgentsSyncRepositoryFormatError
from sase.agents_sync.links import hosted_provider
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.publication_validation import snapshot_path
from sase.agents_sync.v2_io import (
    check_manifest_write_size,
    check_snapshot_write_size,
    content_digest,
    owner_hood_directory_names,
    owner_manifest_path,
    read_owner_manifest,
    v2_json_bytes,
)
from sase.agents_sync.v2_models import (
    V2HoodSnapshot,
    V2OwnerHoodEntry,
    V2OwnerManifest,
    V2ProjectIdentity,
    is_session_container,
)
from sase.core.agent_identity_facade import AgentOwnerIdentity


def read_local_manifest_strict(
    repo_root: Path,
    owner: AgentOwnerIdentity,
    project: V2ProjectIdentity,
) -> tuple[V2OwnerManifest, tuple[str, ...]]:
    on_disk_hoods = owner_hood_directory_names(repo_root, owner)
    manifest_relative_path = owner_manifest_path(owner)
    if not (repo_root / manifest_relative_path).is_file() and on_disk_hoods:
        raise AgentsSyncRepositoryFormatError(
            f"owner manifest {manifest_relative_path!r} is missing but "
            f"{len(on_disk_hoods)} on-disk hood director"
            f"{'y' if len(on_disk_hoods) == 1 else 'ies'} exist; refusing to "
            "republish from an empty manifest"
        )
    try:
        previous_manifest = read_owner_manifest(repo_root, owner, project)
    except AgentsSyncRepositoryFormatError:
        raise
    except AgentsSyncFormatError as exc:
        raise AgentsSyncRepositoryFormatError(str(exc)) from exc
    entries = previous_manifest.by_hood()
    unreferenced_hoods = sorted(set(on_disk_hoods) - set(entries))
    if not unreferenced_hoods:
        return previous_manifest, ()
    return previous_manifest, (
        f"owner manifest {manifest_relative_path!r} omits "
        f"{len(unreferenced_hoods)} on-disk hood(s) "
        f"({', '.join(unreferenced_hoods)}); run "
        "`sase agent sync --repair-manifest` to restore them",
    )


def refuse_omitted_research_root(
    repo_root: Path,
    owner: AgentOwnerIdentity,
    entries: dict[str, V2OwnerHoodEntry],
) -> None:
    if "research" in entries:
        return
    relative = snapshot_path(owner, "research")
    if _has_existing_or_aliased_destination(repo_root, relative):
        raise AgentsSyncRepositoryFormatError(
            f"legacy research root {relative!r} is present on disk but absent from "
            "the owner manifest; run `sase agent sync --repair-manifest` before "
            "publishing"
        )


def refuse_omitted_snapshot(
    repo_root: Path,
    owner: AgentOwnerIdentity,
    hood: str,
    entries: dict[str, V2OwnerHoodEntry],
) -> None:
    """Do not replace an on-disk authority absent from the owner manifest."""

    if hood in entries:
        return
    relative = snapshot_path(owner, hood)
    if _has_existing_or_aliased_destination(repo_root, relative):
        raise AgentsSyncRepositoryFormatError(
            f"publication destination {relative!r} is absent from the owner manifest; "
            "run `sase agent sync --repair-manifest` before publishing"
        )


def _has_existing_or_aliased_destination(repo_root: Path, relative: str) -> bool:
    path = repo_root / relative
    readme = path.parent / "README.md"
    for candidate in (path, readme):
        cursor = repo_root
        for part in candidate.relative_to(repo_root).parts:
            cursor = cursor / part
            if cursor.is_symlink():
                return True
        if os.path.lexists(candidate):
            return True
    return False


def migration_repository_error(
    target: ProjectTarget,
    error: BaseException,
) -> AgentsSyncRepositoryFormatError:
    hint = (
        "the bounded full-reconciliation recovery path is "
        f"`sase agent sync --project {target.project_key}`"
    )
    message = str(error)
    if hint not in message:
        message = f"{message}; {hint}"
    return AgentsSyncRepositoryFormatError(
        message,
        item_errors=getattr(error, "item_errors", ()),
    )


def check_local_manifest_write_size(
    hood_count: int,
    manifest_bytes: bytes,
) -> None:
    try:
        check_manifest_write_size(hood_count, manifest_bytes)
    except AgentsSyncRepositoryFormatError:
        raise
    except AgentsSyncFormatError as exc:
        raise AgentsSyncRepositoryFormatError(str(exc)) from exc


def count_changed_snapshots(
    hoods: set[str],
    snapshots: dict[SnapshotKey, V2HoodSnapshot],
    original_entries: dict[str, V2OwnerHoodEntry],
) -> tuple[int, int, int, int, int]:
    """Count final affected outputs once against the pre-plan manifest."""

    published = refreshed = unchanged = sessions = runs = 0
    snapshots_by_hood = {key[2]: value for key, value in snapshots.items()}
    for hood in sorted(hoods):
        snapshot = snapshots_by_hood.get(hood)
        if snapshot is None:
            # The root is intentionally absent after a successful split.
            continue
        encoded = v2_json_bytes(snapshot.to_json_dict())
        check_snapshot_write_size(hood, encoded)
        entry = V2OwnerHoodEntry(
            content_digest(encoded),
            None,
            len(snapshot.runs),
            sum(is_session_container(item.kind) for item in snapshot.containers),
        )
        prior = original_entries.get(hood)
        if prior is None:
            published += 1
        elif prior.digest == entry.digest:
            unchanged += 1
        else:
            refreshed += 1
        if prior is None or prior.digest != entry.digest:
            sessions += entry.agent_session_count
            runs += entry.run_count
    return published, refreshed, unchanged, sessions, runs


def commit_url_base(remote_url: str | None) -> str | None:
    if remote_url is None:
        return None
    sentinel_sha = "0" * 7
    commit_url = github_commit_url(
        remote_url,
        provider=hosted_provider(remote_url),
        sha=sentinel_sha,
    )
    if commit_url is None:
        return None
    return commit_url.removesuffix(f"/{sentinel_sha}")
