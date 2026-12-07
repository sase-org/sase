"""Restore or fail closed when a managed checkout has no remote baseline.

A missing ``origin`` made unpushed scans and VCS provider resolution look
like a clean, fully-pushed tree. Callers restore the managed origin first,
then treat a still-missing tracking ref as ``remote_baseline_missing``
instead of success.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from dataclasses import dataclass

from sase.llm_provider.commit_finalizer_git_paths import normalize_path
from sase.llm_provider.commit_finalizer_git_status import git_remote_tracking_ref

_logger = logging.getLogger(__name__)

_IN_SCOPE_KINDS = frozenset({"main", "sibling", "linked", "external"})


class RemoteBaselineMissing(RuntimeError):
    """A managed checkout still has no remote tracking ref after restore."""

    def __init__(self, repo_path: str) -> None:
        self.repo_path = repo_path
        super().__init__(f"remote baseline missing for {repo_path}")


@dataclass(frozen=True)
class _ManagedCheckoutIdentity:
    """Authoritative identity needed to reconcile a managed checkout."""

    primary_dir: str | None
    canonical_remote_url: str | None = None
    from_checkout_marker: bool = False


def _managed_checkout_identity(
    repo_dir: str,
    *,
    project_dir: str | None = None,
    artifact_root: Path | None = None,
) -> _ManagedCheckoutIdentity | None:
    """Resolve managed ownership from markers or repository metadata.

    Linked clones created by ``materialize_linked_repo_workspace`` do not
    carry ``.sase/checkout.json``. Their exact path, primary checkout, and
    canonical remote are carried by launcher/config metadata instead.
    """

    normalized = normalize_path(repo_dir)
    try:
        from sase.workspace_provider.marker import read_marker

        marker = read_marker(repo_dir)
        if marker is not None:
            primary = marker.primary_workspace_dir.strip() or None
            return _ManagedCheckoutIdentity(
                primary_dir=primary,
                from_checkout_marker=True,
            )
    except Exception:
        pass

    identity = _identity_from_linked_repo_environment(normalized)
    if identity is not None:
        return identity

    if artifact_root is None:
        artifacts_value = (os.environ.get("SASE_ARTIFACTS_DIR") or "").strip()
        artifact_root = Path(artifacts_value) if artifacts_value else None
    identity = _identity_from_project_linked_repos(
        normalized,
        project_dir=project_dir,
        artifact_root=artifact_root,
    )
    return identity


def _identity_from_linked_repo_environment(
    normalized_repo_dir: str,
) -> _ManagedCheckoutIdentity | None:
    try:
        from sase._linked_repo_env import repo_dir_from_entry
        from sase.linked_repos import linked_repo_metadata_from_env
    except Exception:
        return None

    for entry in linked_repo_metadata_from_env(os.environ):
        workspace_dir = repo_dir_from_entry(entry)
        if not workspace_dir or normalize_path(workspace_dir) != normalized_repo_dir:
            continue
        kind = entry.get("kind")
        workspace_num = entry.get("workspace_num")
        primary = entry.get("primary_dir")
        remote = entry.get("remote_url")
        if (
            kind not in {"linked", "sidecar"}
            or not isinstance(workspace_num, int)
            or workspace_num <= 1
        ):
            continue
        return _ManagedCheckoutIdentity(
            primary_dir=(
                normalize_path(primary)
                if isinstance(primary, str) and primary.strip()
                else None
            ),
            canonical_remote_url=(
                remote.strip() if isinstance(remote, str) and remote.strip() else None
            ),
        )
    return None


def _identity_from_project_linked_repos(
    normalized_repo_dir: str,
    *,
    project_dir: str | None,
    artifact_root: Path | None,
) -> _ManagedCheckoutIdentity | None:
    project_file = (os.environ.get("SASE_AGENT_PROJECT_FILE") or "").strip()
    if not project_file:
        return None
    try:
        from sase._linked_repo_markers import opened_linked_repo_records
        from sase.linked_repos import resolve_linked_repos_for_project
        from sase.llm_provider.commit_finalizer_state._workspace_num import (
            workspace_num_for_project_file,
            workspace_num_from_env,
        )

        opened = opened_linked_repo_records(artifact_root)
        opened_paths = {
            normalize_path(record.get("workspace_dir", ""))
            for record in opened.values()
            if record.get("workspace_dir")
        }
        if normalized_repo_dir not in opened_paths:
            return None
        workspace_num = workspace_num_from_env() or workspace_num_for_project_file(
            project_file, project_dir or ""
        )
        if workspace_num is None or workspace_num <= 1:
            return None
        resolution = resolve_linked_repos_for_project(
            project_file=project_file,
            workspace_dir=project_dir or os.getcwd(),
            workspace_num=workspace_num,
            materialize=False,
        )
    except Exception:
        return None

    for repo in resolution.repos:
        if normalize_path(repo.workspace_dir) != normalized_repo_dir:
            continue
        return _ManagedCheckoutIdentity(
            primary_dir=normalize_path(repo.primary_dir),
            canonical_remote_url=repo.remote_url,
        )
    return None


def restore_managed_origin_best_effort(
    repo_dir: str,
    *,
    identity: _ManagedCheckoutIdentity | None = None,
) -> bool:
    """Run origin-restore for *repo_dir*; never raise."""

    try:
        from sase.workspace_provider.utils import reconcile_managed_checkout_origin

        identity = identity or _managed_checkout_identity(repo_dir)
        if identity is None or not identity.primary_dir:
            return False
        return bool(
            reconcile_managed_checkout_origin(
                repo_dir,
                primary_workspace_dir=identity.primary_dir,
                assume_managed_checkout=not identity.from_checkout_marker,
                canonical_remote_url=identity.canonical_remote_url,
            )
        )
    except Exception:
        _logger.debug("Managed origin restore failed for %s", repo_dir, exc_info=True)
        return False


def ensure_managed_remote_baseline(
    repo_dir: str,
    *,
    project_dir: str | None = None,
    artifact_root: Path | None = None,
) -> str | None:
    """Return the remote tracking ref, restoring a managed origin first.

    Unmanaged checkouts with no tracking ref return ``None``. A managed
    checkout that still has none after restore raises
    :class:`RemoteBaselineMissing`. With no checkout, there are no unpushed
    commits a missing origin could hide, so return ``None``.
    """

    if not (Path(repo_dir) / ".git").exists():
        return None
    ref = git_remote_tracking_ref(repo_dir)
    if ref:
        return ref
    identity = _managed_checkout_identity(
        repo_dir,
        project_dir=project_dir,
        artifact_root=artifact_root,
    )
    if identity is None:
        return None
    restore_managed_origin_best_effort(repo_dir, identity=identity)
    ref = git_remote_tracking_ref(repo_dir)
    if ref:
        return ref
    raise RemoteBaselineMissing(normalize_path(repo_dir))


def restore_in_scope_managed_origins(
    project_dir: str,
    artifact_root: Path | None,
) -> tuple[str, ...]:
    """Restore managed in-scope origins and report unresolved baselines."""

    paths = _in_scope_repo_paths(project_dir, artifact_root)
    missing: list[str] = []
    for path in paths:
        identity = _managed_checkout_identity(
            path,
            project_dir=project_dir,
            artifact_root=artifact_root,
        )
        if identity is None or git_remote_tracking_ref(path) is not None:
            continue
        restore_managed_origin_best_effort(path, identity=identity)
        if git_remote_tracking_ref(path) is None:
            missing.append(path)
    return tuple(missing)


def in_scope_repo_paths(
    project_dir: str,
    artifact_root: Path | None,
) -> tuple[str, ...]:
    """Return unique in-scope checkout paths to check for a remote baseline."""

    return _in_scope_repo_paths(project_dir, artifact_root)


def _in_scope_repo_paths(
    project_dir: str,
    artifact_root: Path | None,
) -> tuple[str, ...]:
    order: list[str] = []
    seen: set[str] = set()

    def _add(path: str) -> None:
        key = normalize_path(path)
        if key in seen:
            return
        seen.add(key)
        order.append(key)

    _add(project_dir)
    if artifact_root is None:
        return tuple(order)
    try:
        from sase.llm_provider.commit_finalizer_baseline import (
            load_finalizer_baseline_records,
        )

        records = load_finalizer_baseline_records(Path(artifact_root))
    except Exception:
        return tuple(order)
    if not records:
        return tuple(order)
    for record in records:
        if record.kind in _IN_SCOPE_KINDS and record.path:
            if not (Path(record.path) / ".git").exists():
                _logger.debug(
                    "Skipping remote-baseline check for missing checkout %s",
                    record.path,
                )
                continue
            _add(record.path)
    return tuple(order)


__all__ = [
    "RemoteBaselineMissing",
    "ensure_managed_remote_baseline",
    "in_scope_repo_paths",
    "restore_in_scope_managed_origins",
    "restore_managed_origin_best_effort",
]
