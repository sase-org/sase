"""Restore or fail closed when a managed checkout has no remote baseline.

A missing ``origin`` made unpushed scans and VCS provider resolution look
like a clean, fully-pushed tree. Callers restore the managed origin first,
then treat a still-missing tracking ref as ``remote_baseline_missing``
instead of success.
"""

from __future__ import annotations

import logging
from pathlib import Path

from sase.llm_provider.commit_finalizer_git_paths import normalize_path
from sase.llm_provider.commit_finalizer_git_status import git_remote_tracking_ref

_logger = logging.getLogger(__name__)

_IN_SCOPE_KINDS = frozenset({"main", "sibling", "linked", "external"})


class RemoteBaselineMissing(RuntimeError):
    """A managed checkout still has no remote tracking ref after restore."""

    def __init__(self, repo_path: str) -> None:
        self.repo_path = repo_path
        super().__init__(f"remote baseline missing for {repo_path}")


def _is_managed_checkout(repo_dir: str) -> bool:
    """Return whether *repo_dir* is a numbered managed checkout root."""

    try:
        from sase.workspace_provider.marker import read_marker

        return read_marker(repo_dir) is not None
    except Exception:
        return False


def restore_managed_origin_best_effort(repo_dir: str) -> bool:
    """Run origin-restore for *repo_dir*; never raise."""

    try:
        from sase.workspace_provider.utils import reconcile_managed_checkout_origin

        return bool(reconcile_managed_checkout_origin(repo_dir))
    except Exception:
        _logger.debug("Managed origin restore failed for %s", repo_dir, exc_info=True)
        return False


def ensure_managed_remote_baseline(repo_dir: str) -> str | None:
    """Return the remote tracking ref, restoring a managed origin first.

    Unmanaged checkouts with no tracking ref return ``None``. A managed
    checkout that still has none after restore raises
    :class:`RemoteBaselineMissing`.
    """

    ref = git_remote_tracking_ref(repo_dir)
    if ref:
        return ref
    if not _is_managed_checkout(repo_dir):
        return None
    restore_managed_origin_best_effort(repo_dir)
    ref = git_remote_tracking_ref(repo_dir)
    if ref:
        return ref
    raise RemoteBaselineMissing(normalize_path(repo_dir))


def restore_in_scope_managed_origins(
    project_dir: str,
    artifact_root: Path | None,
) -> None:
    """Best-effort origin restore for the main repo and in-scope baselines."""

    paths = _in_scope_repo_paths(project_dir, artifact_root)
    for path in paths:
        if _is_managed_checkout(path) and git_remote_tracking_ref(path) is None:
            restore_managed_origin_best_effort(path)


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
            _add(record.path)
    return tuple(order)


__all__ = [
    "RemoteBaselineMissing",
    "ensure_managed_remote_baseline",
    "in_scope_repo_paths",
    "restore_in_scope_managed_origins",
    "restore_managed_origin_best_effort",
]
