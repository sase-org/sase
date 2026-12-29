"""Publish a planned adoption of a renamed project's former key.

Each document sidecar gets at most one commit, which adds or changes only
``link-events/PROJECT.json``. A competing change is never integrated into that
commit; only a fresh fetch decides whether the record was published. The local
confirmation is saved last, so an interrupted run is finished by a new preview
and apply.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
from pathlib import Path
import subprocess
from typing import TYPE_CHECKING

from sase.agents_sync.io import atomic_write_bytes
from sase.core.paths import sase_projects_dir
from sase.memory.locks import locked_file
from sase.sdd._artifact_link_adopt_plan import (
    AdoptRole,
    AdoptSidecar,
    ArtifactLinkAdoptError,
    ArtifactLinkAdoptPlan,
    adopt_git,
    plan_artifact_link_adoption,
)
from sase.sdd._artifact_link_commit import commit_artifact_link_indexes
from sase.sdd._artifact_link_event_canonical import ARTIFACT_LINK_EVENT_LOCK_FILENAME
from sase.sdd._artifact_link_project_identity import (
    ARTIFACT_LINK_PROJECT_IDENTITY_RELATIVE_PATH,
    adopted_project_identity,
    local_adoption_path,
    read_local_adoption,
)
from sase.sdd._git_contention import store_git_write_lock

if TYPE_CHECKING:
    from sase.sdd._artifact_link_store_impl import ArtifactLinkStore

_RECORD = ARTIFACT_LINK_PROJECT_IDENTITY_RELATIVE_PATH.as_posix()


@dataclass(frozen=True, slots=True)
class _AdoptPublication:
    """A confirmed record. ``by_peer`` means another writer published it."""

    role: str
    commit: str
    by_peer: bool


@dataclass(frozen=True, slots=True)
class ArtifactLinkAdoptReport:
    """What one apply published and confirmed."""

    plan: ArtifactLinkAdoptPlan
    published: tuple[_AdoptPublication, ...]
    local_confirmation_written: bool

    def to_json_dict(self) -> dict[str, object]:
        return {
            **self.plan.to_json_dict(),
            "applied": True,
            "local_confirmation_written": self.local_confirmation_written,
            "published": [
                {"by_peer": item.by_peer, "commit": item.commit, "role": item.role}
                for item in self.published
            ],
        }


def apply_artifact_link_adoption(
    store: ArtifactLinkStore, former_key: str, token: str
) -> ArtifactLinkAdoptReport:
    """Publish *former_key*'s adoption if *token* still matches the store.

    *store* must be the machine store, whose clones were just refreshed.
    """

    sidecars = _machine_sidecars(store)
    project_key = store.project_key
    lock_path = sase_projects_dir() / project_key / ARTIFACT_LINK_EVENT_LOCK_FILENAME
    with (
        locked_file(lock_path, fcntl.LOCK_EX),
        _write_locks([sidecar.root for sidecar in sidecars]),
    ):
        for sidecar in sidecars:
            _git(sidecar.root, "fetch", "origin")
        plan = plan_artifact_link_adoption(
            project_key, former_key, sidecars, lock_queues=True
        )
        for role in plan.roles:
            if role.head != adopt_git(role.sidecar.root, "rev-parse", "@{upstream}"):
                raise ArtifactLinkAdoptError(
                    f"the {role.sidecar.role} clone is behind its remote; preview again"
                )
        if plan.token != token:
            raise ArtifactLinkAdoptError(
                f"token {token} does not match the store as it is now; preview again"
            )
        published = tuple(_publish_record(store, role) for role in plan.changed_roles)
        written = _confirm_locally(project_key, former_key)
    return ArtifactLinkAdoptReport(plan, published, written)


def _machine_sidecars(store: ArtifactLinkStore) -> tuple[AdoptSidecar, ...]:
    """Return every document sidecar, refusing a store that is missing one."""

    from sase.sdd._store_types import document_sidecar_roles

    unresolved = sorted(store.unresolved_document_kinds)
    if unresolved or store.sdd_store is None:
        raise ArtifactLinkAdoptError(
            f"document sidecars are unavailable: {', '.join(unresolved) or 'all'}"
        )
    sidecars: list[AdoptSidecar] = []
    for role in document_sidecar_roles(
        store.sdd_store.split_sidecar_roles(), include_plans=True
    ):
        remote_url = store.sdd_store.remote_url_for_kind(role)
        if remote_url is None:
            raise ArtifactLinkAdoptError(f"sidecar {role} has no configured remote")
        root = store.sdd_store.repo_root_for_kind(role).resolve(strict=False)
        sidecars.append(AdoptSidecar(role, root, remote_url))
    return tuple(sidecars)


@contextmanager
def _write_locks(roots: list[Path]) -> Iterator[None]:
    """Hold every sidecar's store write lock, taken in one fixed order."""

    ordered = sorted(set(roots))
    if not ordered:
        yield
        return
    with store_git_write_lock(
        ordered[0], op="artifact_link.adopt_project", mutates_worktree=True
    ) as locked:
        if not locked:
            raise ArtifactLinkAdoptError(f"{ordered[0]} is busy; try again")
        with _write_locks(ordered[1:]):
            yield


def _publish_record(store: ArtifactLinkStore, role: AdoptRole) -> _AdoptPublication:
    """Commit, push and confirm one sidecar's record."""

    root, base = role.sidecar.root, role.head
    branch = adopt_git(root, "symbolic-ref", "--short", "HEAD")
    sha = _commit_record(store, role)
    push_problem: str | None = None
    try:
        _git(root, "push", "origin", f"{sha}:refs/heads/{branch}")
    except ArtifactLinkAdoptError as exc:
        push_problem = str(exc)
    # The push result proves nothing by itself: it can time out after the
    # remote accepted it. Only a fresh fetch counts.
    try:
        _git(root, "fetch", "origin")
        tip = adopt_git(root, "rev-parse", "@{upstream}")
        ours = _is_ancestor(root, sha, tip)
    except ArtifactLinkAdoptError as exc:
        # Dropping the commit is safe even if the push went through, because
        # the next preview then finds the record on the remote.
        _undo_attempt(root, base)
        raise ArtifactLinkAdoptError(
            f"could not confirm the {role.sidecar.role} push ({exc}); preview again"
        ) from exc
    if not ours:
        _undo_attempt(root, base)
    if _record_at(root, tip) != role.record:
        detail = f" ({push_problem})" if push_problem else ""
        raise ArtifactLinkAdoptError(
            f"the {role.sidecar.role} record was not published{detail}; preview again"
        )
    if ours:
        return _AdoptPublication(role.sidecar.role, sha, by_peer=False)
    _git(root, "merge", "--ff-only", tip)
    commit = adopt_git(root, "log", "-1", "--format=%H", tip, "--", _RECORD)
    return _AdoptPublication(role.sidecar.role, commit or tip, by_peer=True)


def _commit_record(store: ArtifactLinkStore, role: AdoptRole) -> str:
    """Install and commit one record, or restore the clone to its old head.

    The caller holds the write lock and found the clone clean at that head, so
    every change here belongs to this attempt.
    """

    root, base = role.sidecar.root, role.head
    path = root / ARTIFACT_LINK_PROJECT_IDENTITY_RELATIVE_PATH
    try:
        atomic_write_bytes(path, role.record)
        commit_artifact_link_indexes(
            (),
            store=store.sdd_store,
            project_key=store.project_key,
            repo_roots=(root,),
            extra_paths_by_root={root: [path]},
            already_locked=True,
            mutation_origin="machine",
            push_after_commit=False,
            ensure_lock_ignore=False,
            message="chore(artifact-links): record former project key",
        )
        head = adopt_git(root, "rev-parse", "HEAD")
        _require_exact_commit(root, base, head, role.record)
        return head
    except BaseException as exc:
        try:
            _undo_attempt(root, base)
        except Exception as undo_exc:  # noqa: BLE001 - report both failures.
            raise ArtifactLinkAdoptError(
                f"{exc}; restoring {root} also failed: {undo_exc}"
            ) from exc
        raise


def _require_exact_commit(root: Path, base: str, head: str, record: bytes) -> None:
    """Require one commit on *base* that changes only the record."""

    if adopt_git(root, "rev-list", "--parents", f"{base}..{head}") != f"{head} {base}":
        raise ArtifactLinkAdoptError("the adoption did not produce exactly one commit")
    if adopt_git(root, "status", "--porcelain=v1", "--untracked-files=all"):
        raise ArtifactLinkAdoptError("the adoption left uncommitted changes")
    changed = adopt_git(root, "diff", "--no-renames", "--name-only", base, head)
    if changed.splitlines() != [_RECORD]:
        raise ArtifactLinkAdoptError(
            f"the commit would also change other files: {', '.join(changed.split())}"
        )
    if _record_at(root, head) != record:
        raise ArtifactLinkAdoptError("the committed record does not match the preview")


def _undo_attempt(root: Path, base: str) -> None:
    """Drop this attempt's record or its commit, and nothing else.

    ``--keep`` refuses to discard an uncommitted change it does not own.
    """

    head = adopt_git(root, "rev-parse", "HEAD")
    if head != base:
        if (
            adopt_git(root, "rev-list", "--parents", f"{base}..{head}")
            != f"{head} {base}"
        ):
            raise ArtifactLinkAdoptError(f"HEAD moved unexpectedly to {head}")
        _git(root, "reset", "--keep", base)
        return
    _git(root, "reset", "--quiet", "--", _RECORD)
    if _record_at(root, base) is None:
        (root / _RECORD).unlink(missing_ok=True)
    else:
        _git(root, "checkout", base, "--", _RECORD)


def _confirm_locally(project_key: str, former_key: str) -> bool:
    """Record that this machine's former project state belongs to this project."""

    _record, payload, changed = adopted_project_identity(
        project_key, former_key, read_local_adoption(project_key)
    )
    if changed:
        atomic_write_bytes(local_adoption_path(project_key), payload)
    return changed


def _record_at(root: Path, revision: str) -> bytes | None:
    result = _run(root, "show", f"{revision}:{_RECORD}")
    return result.stdout if result.returncode == 0 else None


def _is_ancestor(root: Path, ancestor: str, tip: str) -> bool:
    return _run(root, "merge-base", "--is-ancestor", ancestor, tip).returncode == 0


def _git(root: Path, *args: str) -> None:
    result = _run(root, *args)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).decode("utf-8", errors="replace")
        raise ArtifactLinkAdoptError(
            f"git {args[0]} failed in {root}: {detail.strip() or 'no output'}"
        )


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    from sase.sdd._git import SddGitCommandTimeout, run_sdd_git

    try:
        return run_sdd_git(
            list(args),
            cwd=root,
            op=f"artifact_link.adopt_project.{args[0]}",
            check=False,
            capture_output=True,
        )
    except SddGitCommandTimeout as exc:
        raise ArtifactLinkAdoptError(f"git {args[0]} timed out: {exc}") from exc


__all__ = ["ArtifactLinkAdoptReport", "apply_artifact_link_adoption"]
