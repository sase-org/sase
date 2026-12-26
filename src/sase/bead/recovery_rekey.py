"""Move a renamed project's recovery records to its current key.

A project's key comes from ``owner/repo``, so renaming the repository changes
the key while the records under ``recovery/`` keep the old one. The core then
rejects them and epic recovery stays off. ``sase bead doctor`` reports the
mismatch and offers this repair; nothing here runs on its own, because a
mismatch can also mean the wrong store.

The core moves the records. This module checks who owns the store, publishes
the move as exactly one commit on the fetched upstream, and confirms what was
published. It never integrates a competing change into that commit, because a
rebase over a concurrent old-key claim would publish a mixture of both keys.
"""

from __future__ import annotations

import io
import subprocess
import tarfile
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING

from sase.core.recovery_facade import (
    RECOVERY_STATE_ARMED,
    RECOVERY_STATE_REKEYED,
    RecoveryActivation,
    RecoveryClaim,
    RecoveryStoreInspect,
    inspect_recovery_activation,
    inspect_recovery_store,
    rekey_recovery_project,
)

if TYPE_CHECKING:
    from sase.workspace_provider.ownership import OperationContext

_RECOVERY_DIR = "recovery"
_ACTIVATION_PATH = f"{_RECOVERY_DIR}/activation.json"
_LEASE_WORKFLOW = "epic_recovery_rekey"
_LEASE_HOLDER = "bead-doctor"


class _RecoveryRekeyError(RuntimeError):
    """The move was refused, or could not be published and confirmed."""


@dataclass(frozen=True, slots=True)
class RecoveryRekeyPreview:
    """Everything one move would carry over, read under the stored key."""

    from_project_id: str
    to_project_id: str
    activation: RecoveryActivation
    claims: tuple[RecoveryClaim, ...]


@dataclass(frozen=True, slots=True)
class _RecoveryRekeyPublication:
    """A confirmed move. ``by_peer`` means another writer published it."""

    commit: str
    by_peer: bool


type _CommitRecords = Callable[[Path, str], bool]


def stale_recovery_identity(beads_dir: Path) -> tuple[str, str] | None:
    """Return ``(stored_key, current_key)`` when the records name another key.

    Returns ``None`` when the owning project is unknown, and for every record
    that is absent, correct, or damaged in some other way.
    """
    from sase.bead.prefix_policy import owning_project_key

    project = owning_project_key(beads_dir)
    if project is None:
        return None
    try:
        inspected = inspect_recovery_activation(str(beads_dir), project)
    except Exception:  # noqa: BLE001 - an unreadable store is not a rename.
        return None
    if inspected.stored_project_id is None:
        return None
    return inspected.stored_project_id, project


def plan_recovery_rekey(beads_dir: Path) -> RecoveryRekeyPreview | None:
    """Return the move this store needs, or ``None`` when it needs none.

    Raises :class:`_RecoveryRekeyError` when the records should not be moved:
    the store does not belong to the current project, the stored key still
    belongs to an enabled project, or a record is unsafe to carry over.
    """
    identity = stale_recovery_identity(beads_dir)
    if identity is None:
        return None
    stored, project = identity
    _require_same_owner(project, beads_dir)
    _require_remote(_store_root(beads_dir), _configured_beads_remote(project))
    _require_retired_key(stored)
    return _read_preview(beads_dir, stored, project)


def publish_recovery_rekey(preview: RecoveryRekeyPreview) -> _RecoveryRekeyPublication:
    """Publish *preview* through a dedicated machine lease and confirm it."""
    from sase.bead.background_store import (
        schedule_beads_sidecar_convergence,
        writable_bead_store_for_machine,
    )

    remote_url = _configured_beads_remote(preview.to_project_id)
    _require_retired_key(preview.from_project_id)
    with writable_bead_store_for_machine(
        preview.to_project_id,
        workflow=_LEASE_WORKFLOW,
        holder=_LEASE_HOLDER,
        prefer_existing_claim=False,
    ) as store:
        result = _publish_recovery_rekey_in_store(
            store.beads_dir,
            preview,
            remote_url=remote_url,
            commit=_machine_commit(store.context),
        )
        schedule_beads_sidecar_convergence(store.project)
        return result


def _publish_recovery_rekey_in_store(
    beads_dir: Path,
    preview: RecoveryRekeyPreview,
    *,
    remote_url: str,
    commit: _CommitRecords,
) -> _RecoveryRekeyPublication:
    """Move, commit, push, and confirm *preview* in one writable clone."""
    from sase.bead.sync import bead_store_write_lock, refresh_bead_store

    root = _store_root(beads_dir)
    _require_remote(root, remote_url)
    branch = _upstream_branch(root)
    refresh_bead_store(beads_dir)
    with bead_store_write_lock(beads_dir) as locked:
        if not locked:
            raise _RecoveryRekeyError("the bead store write lock is not held")
        _require_clean(root)
        _fetch(root)
        base = _git(root, "rev-parse", "HEAD")
        if base != _git(root, "rev-parse", "@{upstream}"):
            raise _RecoveryRekeyError(
                "the leased bead store has commits that are not published"
            )
        if _holds_move(root, base, preview):
            return _RecoveryRekeyPublication(_move_commit(root, base), by_peer=True)
        current = _read_preview(
            beads_dir, preview.from_project_id, preview.to_project_id
        )
        if current != preview:
            raise _RecoveryRekeyError("recovery records changed after the preview")
        sha = _commit_move(beads_dir, root, base, preview, commit)
    return _push_and_confirm(beads_dir, root, branch, base, sha, preview)


# --- Ownership -------------------------------------------------------------


def _require_same_owner(project: str, beads_dir: Path) -> None:
    """Refuse when the store's own location names a different project."""
    from sase.bead.project_name import infer_project_name_from_cwd

    store_owner = infer_project_name_from_cwd(str(beads_dir))
    if store_owner and store_owner != project:
        raise _RecoveryRekeyError(
            f"this bead store belongs to {store_owner}, not {project}"
        )


def _enabled_workspaces() -> dict[str, str | None]:
    """Return every enabled project's exact key and primary workspace."""
    from sase.core.paths import sase_projects_dir
    from sase.core.project_lifecycle_facade import list_project_records

    return {
        record.project_name: record.workspace_dir
        for record in list_project_records(sase_projects_dir(), ("enabled",))
    }


def _require_retired_key(project_key: str) -> None:
    if project_key in _enabled_workspaces():
        raise _RecoveryRekeyError(
            f"{project_key} is still an enabled project, so these may be its records"
        )


def _configured_beads_remote(project: str) -> str:
    """Return the remote of *project*'s configured beads repository."""
    from sase.bead.cli_location import resolve_beads_location

    workspace = _enabled_workspaces().get(project)
    if not workspace:
        raise _RecoveryRekeyError(f"{project} is not an enabled project here")
    location = resolve_beads_location(Path(workspace).expanduser())
    if location is None or not location.expected_remote_url:
        raise _RecoveryRekeyError(f"{project} has no configured beads repository")
    return location.expected_remote_url


def _store_root(beads_dir: Path) -> Path:
    from sase.bead._sync_git import find_git_root

    root = find_git_root(beads_dir)
    if root is None or root.resolve() != beads_dir.resolve():
        raise _RecoveryRekeyError("this bead store is not its own Git repository")
    return root


def _require_remote(root: Path, remote_url: str) -> None:
    """Require ``origin`` to fetch from and push to exactly *remote_url*."""
    from sase._git_remote import git_remotes_match

    for direction in ((), ("--push",)):
        urls = _git(
            root, "remote", "get-url", *direction, "--all", "origin"
        ).splitlines()
        if len(urls) != 1 or not git_remotes_match(urls[0], remote_url):
            raise _RecoveryRekeyError(
                "this clone's origin is not the project's configured beads repository"
            )


def _upstream_branch(root: Path) -> str:
    branch = _git(root, "symbolic-ref", "--short", "HEAD")
    upstream = _git(root, "rev-parse", "--abbrev-ref", "@{upstream}")
    if upstream != f"origin/{branch}":
        raise _RecoveryRekeyError(f"{branch} tracks {upstream}, not origin/{branch}")
    return branch


# --- Records ---------------------------------------------------------------


def _read_preview(beads_dir: Path, stored: str, project: str) -> RecoveryRekeyPreview:
    """Read every record under *stored*, the key it was written with.

    Inspecting under the new key would report all of them as malformed.
    """
    from sase.bead.recovery_submit import claim_replays_under

    inspected = inspect_recovery_store(str(beads_dir), stored)
    activation = inspected.activation.activation
    if inspected.activation.state != RECOVERY_STATE_ARMED or activation is None:
        detail = inspected.activation.diagnostic or inspected.activation.state
        raise _RecoveryRekeyError(f"the recovery activation cannot be moved: {detail}")
    claims: list[RecoveryClaim] = []
    for item in inspected.claims:
        if item.claim is None:
            detail = item.diagnostic or item.state
            raise _RecoveryRekeyError(
                f"recovery claim {item.claim_key} cannot be moved: {detail}"
            )
        if claim_replays_under(project, item.claim):
            raise _RecoveryRekeyError(
                f"the claim for {item.claim.epic_id} already carries {project}'s own "
                "identity, so moving it could launch that recovery again"
            )
        claims.append(item.claim)
    claims.sort(key=lambda claim: (claim.epic_id, claim.close_token))
    return RecoveryRekeyPreview(stored, project, activation, tuple(claims))


def _records_at(root: Path, revision: str, project: str) -> RecoveryStoreInspect:
    """Inspect the recovery records of one commit through the core."""
    archive = _run(root, "archive", "--format=tar", revision, "--", _RECOVERY_DIR)
    with tempfile.TemporaryDirectory(prefix="sase-recovery-") as temp:
        with tarfile.open(fileobj=io.BytesIO(archive.stdout)) as tar:
            tar.extractall(temp, filter="data")
        return inspect_recovery_store(temp, project)


def _holds_move(root: Path, revision: str, preview: RecoveryRekeyPreview) -> bool:
    """Return whether *revision* carries the whole move and no old-key record.

    A matching activation key alone is not enough: a claim that did not move
    is an epic that could be recovered twice. New claims may exist beside the
    moved ones.
    """
    project = preview.to_project_id
    inspected = _records_at(root, revision, project)
    if inspected.activation.activation != replace(
        preview.activation, project_id=project
    ):
        return False
    published = {
        (item.epic_id, item.close_token): item.claim for item in inspected.claims
    }
    if any(claim is None for claim in published.values()):
        return False
    return all(
        published.get((claim.epic_id, claim.close_token))
        == replace(claim, project_id=project)
        for claim in preview.claims
    )


# --- Commit ----------------------------------------------------------------


def _machine_commit(context: OperationContext) -> _CommitRecords:
    from sase.bead.sync import commit_recovery_records

    return lambda beads_dir, message: commit_recovery_records(
        beads_dir,
        message=message,
        already_locked=True,
        mutation_origin="machine",
        operation_context=context,
    )


def _commit_move(
    beads_dir: Path,
    root: Path,
    base: str,
    preview: RecoveryRekeyPreview,
    commit: _CommitRecords,
) -> str:
    """Move the records and commit them, or restore the clone to *base*.

    The caller holds the store write lock and found the clone clean at *base*,
    so every change here belongs to this attempt.
    """
    try:
        moved = rekey_recovery_project(
            str(beads_dir),
            {
                "from_project_id": preview.from_project_id,
                "to_project_id": preview.to_project_id,
            },
        )
        if moved.state != RECOVERY_STATE_REKEYED:
            raise _RecoveryRekeyError(
                f"the core did not move the records: {moved.diagnostic or moved.state}"
            )
        commit(
            beads_dir,
            "chore(beads): move recovery records to project key "
            f"{preview.to_project_id}",
        )
        head = _git(root, "rev-parse", "HEAD")
        _require_exact_commit(root, base, head, preview)
        return head
    except BaseException as exc:
        try:
            _undo_attempt(root, base)
        except Exception as undo_exc:  # noqa: BLE001 - report both failures.
            raise _RecoveryRekeyError(
                f"{exc}; restoring the leased clone also failed: {undo_exc}"
            ) from exc
        raise


def _require_exact_commit(
    root: Path, base: str, head: str, preview: RecoveryRekeyPreview
) -> None:
    """Require one commit on *base* that changes only the moved records.

    The shared commit helper can also migrate unrelated store files.
    """
    if _git(root, "rev-list", "--parents", f"{base}..{head}") != f"{head} {base}":
        raise _RecoveryRekeyError("the move did not produce exactly one commit")
    _require_clean(root)
    fields = _git(root, "diff", "--no-renames", "--name-status", "-z", base, head)
    parts = fields.rstrip("\0").split("\0")
    statuses, paths = parts[::2], parts[1::2]
    unrelated = [path for path in paths if not path.startswith(f"{_RECOVERY_DIR}/")]
    if unrelated:
        raise _RecoveryRekeyError(
            f"the commit would also change unrelated files: {', '.join(unrelated)}"
        )
    count = len(preview.claims)
    if sorted(statuses) != ["A"] * count + ["D"] * count + ["M"]:
        raise _RecoveryRekeyError("the commit does not match the previewed records")
    if not _holds_move(root, head, preview):
        raise _RecoveryRekeyError("the committed records do not match the preview")


def _undo_attempt(root: Path, base: str) -> None:
    """Restore the recovery records, or drop this attempt's commit.

    ``--keep`` refuses to discard an uncommitted change it does not own.
    """
    head = _git(root, "rev-parse", "HEAD")
    if head == base:
        _git_write(
            root,
            "restore",
            f"--source={base}",
            "--staged",
            "--worktree",
            "--",
            _RECOVERY_DIR,
        )
        _git_write(root, "clean", "-fdq", "--", _RECOVERY_DIR)
        return
    if _git(root, "rev-list", "--parents", f"{base}..{head}") != f"{head} {base}":
        raise _RecoveryRekeyError(f"HEAD moved unexpectedly to {head}")
    _git_write(root, "reset", "--keep", base)


# --- Publication -----------------------------------------------------------


def _push_and_confirm(
    beads_dir: Path,
    root: Path,
    branch: str,
    base: str,
    sha: str,
    preview: RecoveryRekeyPreview,
) -> _RecoveryRekeyPublication:
    """Push exactly *sha*, then trust only what a fresh fetch shows.

    The push result is not proof either way: it can time out after the remote
    accepted it, and a rejected push can mean that a peer made the same move.
    """
    push_problem = _push(root, sha, branch)
    try:
        _fetch(root)
    except _RecoveryRekeyError as exc:
        # Dropping the local commit is safe even if the push went through: the
        # remote has it then, and a repeat run confirms it from there. Leaving
        # it would let a later sync rebase it over someone else's claim.
        _drop_commit(beads_dir, root, base, sha)
        raise _RecoveryRekeyError(
            f"could not confirm the push ({exc}); run the repair again"
        ) from exc
    tip = _git(root, "rev-parse", "@{upstream}")
    ours = _is_ancestor(root, sha, tip)
    if not ours:
        _drop_commit(beads_dir, root, base, sha)
    if not _holds_move(root, tip, preview):
        detail = f" ({push_problem})" if push_problem else ""
        raise _RecoveryRekeyError(
            f"the published recovery records changed during the repair{detail}; "
            "run it again"
        )
    if ours:
        return _RecoveryRekeyPublication(sha, by_peer=False)
    return _RecoveryRekeyPublication(_move_commit(root, tip), by_peer=True)


def _push(root: Path, sha: str, branch: str) -> str | None:
    """Fast-forward *branch* to *sha*; return the problem, if there was one."""
    try:
        _run(root, "push", "origin", f"{sha}:refs/heads/{branch}")
    except _RecoveryRekeyError as exc:
        return str(exc)
    return None


def _drop_commit(beads_dir: Path, root: Path, base: str, sha: str) -> None:
    from sase.bead.sync import bead_store_write_lock

    with bead_store_write_lock(beads_dir):
        if _git(root, "rev-parse", "HEAD") == sha:
            _undo_attempt(root, base)


def _move_commit(root: Path, tip: str) -> str:
    """Return the published commit that last wrote the activation."""
    return _git(root, "log", "-1", "--format=%H", tip, "--", _ACTIVATION_PATH) or tip


# --- Git -------------------------------------------------------------------


def _require_clean(root: Path) -> None:
    if _git(root, "status", "--porcelain=v1", "--untracked-files=all"):
        raise _RecoveryRekeyError("the leased bead store has uncommitted changes")


def _fetch(root: Path) -> None:
    _run(root, "fetch", "origin")


def _is_ancestor(root: Path, ancestor: str, tip: str) -> bool:
    from sase.sdd._git import run_sdd_git

    result = run_sdd_git(
        ["merge-base", "--is-ancestor", ancestor, tip],
        cwd=root,
        op="bead.recovery_rekey.is_ancestor",
        check=False,
        capture_output=True,
    )
    return result.returncode == 0


def _git(root: Path, *args: str) -> str:
    return _run(root, *args).stdout.decode("utf-8", errors="replace").strip()


def _run(root: Path, *args: str) -> subprocess.CompletedProcess[bytes]:
    from sase.sdd._git import SddGitCommandTimeout, run_sdd_git

    try:
        result = run_sdd_git(
            list(args),
            cwd=root,
            op=f"bead.recovery_rekey.{args[0]}",
            check=False,
            capture_output=True,
        )
    except SddGitCommandTimeout as exc:
        raise _RecoveryRekeyError(f"git {args[0]} timed out: {exc}") from exc
    return _checked(args[0], result)


def _git_write(root: Path, *args: str) -> None:
    from sase.sdd._git_contention import run_sdd_git_write

    result = run_sdd_git_write(
        list(args),
        cwd=root,
        op=f"bead.recovery_rekey.{args[0]}",
        check=False,
        capture_output=True,
    )
    _checked(args[0], result)


def _checked(
    command: str, result: subprocess.CompletedProcess[bytes]
) -> subprocess.CompletedProcess[bytes]:
    if result.returncode != 0:
        output = result.stderr or result.stdout or b""
        detail = output.decode("utf-8", errors="replace").strip()
        raise _RecoveryRekeyError(f"git {command} failed: {detail or 'no output'}")
    return result


__all__ = [
    "RecoveryRekeyPreview",
    "plan_recovery_rekey",
    "publish_recovery_rekey",
    "stale_recovery_identity",
]
