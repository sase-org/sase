"""Keep a stopped turn's workspace until its unfinished work is saved.

A hold has two halves, written in this order:

1. A pending-retention fact beside the claim's owner. The owner's own shutdown,
   member settlement and the stale sweep look for it before they release.
2. A pin on the claim, for the sweeps that only look at the claim.

The process that owns the claim can end while the hold is in place. It then
leaves the claim alone and says so in the fact (:func:`leave_claim_to_stop`),
because from then on only the hold can give the workspace back.

A hold protects files. It never says that anybody may be stopped.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Literal

from sase.running_field import (
    WorkspaceClaim,
    get_claimed_workspaces,
    hold_workspace_claim,
    unpin_workspace_claim,
)
from sase.turns._workspace_retention.pending import (
    pending_retention_matches_owner,
    read_pending_retention,
)
from sase.turns._workspace_retention.types import WorkspaceRetentionOwner
from sase.turns.workspace_retention_pending import (
    PENDING_RETENTION_LOCATOR,
    STOP_HOLD_FIELD,
    clear_pending_retention_identity,
    write_pending_retention_identity,
)

#: Why a settlement left a held claim alone.
WORK_BEING_SAVED = "its unfinished work is still being saved"

_CALLER_TAG = "stop-hold"
_LOCK_TIMEOUT_SECONDS = 10.0


@dataclass(frozen=True, slots=True)
class _StopHold:
    """What a hold remembers, so that a later call can undo or finish it."""

    turn_dir: str
    """The turn whose work is being saved. The claim can be from an earlier
    turn that ran in the same process."""

    was_pinned: bool = False
    """Something else had already pinned the claim, so that pin has to stay."""

    owner_left: Literal["release", "keep"] | None = None
    """The owner is done and left the claim to the hold. This is what it would
    have done with the workspace: free it, or keep it for a person."""

    @property
    def keeps_workspace(self) -> bool:
        """Return whether the workspace stays claimed even once all is saved."""
        return self.was_pinned or self.owner_left == "keep"


def claim_owner(
    project_file: str, claim: WorkspaceClaim
) -> WorkspaceRetentionOwner | None:
    """Return the exact owner of *claim*, or ``None`` if its turn is unknown."""
    from sase.core.agent_artifact_paths import (
        ACE_RUN_WORKFLOW_DIR,
        resolve_agent_artifact_timestamp_path,
    )

    if not claim.artifacts_timestamp or not claim.workflow:
        return None
    artifacts_dir = resolve_agent_artifact_timestamp_path(
        Path(project_file).parent.name, ACE_RUN_WORKFLOW_DIR, claim.artifacts_timestamp
    )
    if not artifacts_dir.is_dir():
        return None
    return WorkspaceRetentionOwner(
        project_file=project_file,
        workspace_num=claim.workspace_num,
        workflow=claim.workflow,
        cl_name=claim.cl_name or "",
        artifacts_timestamp=claim.artifacts_timestamp,
        pid=claim.pid,
        artifacts_dir=str(artifacts_dir),
    )


def current_claim(owner: WorkspaceRetentionOwner) -> WorkspaceClaim | None:
    """Return *owner*'s claim, or ``None`` once it is gone or somebody else's.

    Raises ``OSError`` when the claims cannot be read, which proves neither.
    """
    from sase.core.agent_launch_claims import list_workspace_claims_from_content

    content = Path(owner.project_file).read_text(encoding="utf-8")
    for claim in list_workspace_claims_from_content(content):
        if (
            claim.workspace_num == owner.workspace_num
            and claim.workflow == owner.workflow
            and (claim.cl_name or "") == owner.cl_name
            and claim.artifacts_timestamp == owner.artifacts_timestamp
            and claim.pid == owner.pid
        ):
            return claim
    return None


def read_stop_hold(owner: WorkspaceRetentionOwner) -> _StopHold | None:
    """Return the hold on *owner*'s claim, if there is one."""
    pending = read_pending_retention(owner.artifacts_dir)
    if pending is None or not pending_retention_matches_owner(pending, owner):
        return None
    fields = pending.get(STOP_HOLD_FIELD)
    if not isinstance(fields, dict):
        return None
    left = fields.get("owner_left")
    return _StopHold(
        turn_dir=str(fields.get("turn_dir") or ""),
        was_pinned=fields.get("was_pinned") is True,
        owner_left=left if left in ("release", "keep") else None,
    )


def place_stop_hold(owner: WorkspaceRetentionOwner, turn_dir: str) -> str | None:
    """Hold *owner*'s claim for the turn in *turn_dir*.

    Returns why it could not be held, or ``None`` when it is. Placing a hold
    again changes nothing, so an interrupted one can simply be repeated.
    """
    with _locked(owner):
        claim = current_claim(owner)
        if claim is None:
            return f"workspace #{owner.workspace_num} changed hands"
        previous = read_stop_hold(owner)
        hold = previous or _StopHold(turn_dir, was_pinned=claim.pinned)
        if not _write(owner, replace(hold, turn_dir=turn_dir)):
            return "the hold on its workspace could not be recorded"
        pinned = hold_workspace_claim(
            owner.project_file,
            owner.workspace_num,
            owner.workflow,
            owner.cl_name,
            owner.artifacts_timestamp,
            caller_tag=_CALLER_TAG,
            expected_pid=owner.pid,
        )
        if pinned.success:
            return None
        if previous is None:
            _clear(owner)
        return pinned.error or "its workspace could not be held"


def lift_stop_hold(owner: WorkspaceRetentionOwner) -> bool:
    """Undo a hold and leave the claim as it was before.

    Returns ``False`` when the hold has to be finished instead, because the
    owner already ended and left it to the hold to free the workspace.
    """
    with _locked(owner):
        hold = read_stop_hold(owner)
        if hold is None:
            return True
        if hold.owner_left == "release":
            return False
        if not hold.keeps_workspace:
            unpinned = unpin_workspace_claim(
                owner.project_file,
                owner.workspace_num,
                owner.workflow,
                owner.cl_name,
                owner.artifacts_timestamp,
                expected_pid=owner.pid,
                caller_tag=_CALLER_TAG,
            )
            if not unpinned.success and current_claim(owner) is not None:
                raise OSError(unpinned.error or "its workspace could not be unpinned")
        _clear(owner)
        return True


def end_stop_hold(owner: WorkspaceRetentionOwner) -> None:
    """Forget the hold once the workspace was given back or kept for good."""
    with _locked(owner):
        _clear(owner)


def leave_claim_to_stop(
    project_file: str, workspace_num: int, pid: int, *, keep: bool = False
) -> bool:
    """Return whether the claim of process *pid* is held, and leave it if so.

    Whoever is about to release a claim asks here first. After ``True`` it must
    not touch the claim or the checkout's occupant record. *keep* says that the
    owner wants the workspace kept for a person instead of released.

    A shutdown or a signal handler calls this, so it never raises.
    """
    try:
        owners = [
            claim_owner(project_file, claim)
            for claim in get_claimed_workspaces(project_file)
            if claim.workspace_num == workspace_num and claim.pid == pid
        ]
    except Exception:  # noqa: BLE001 - see the docstring.
        return False
    return any(
        owner is not None and leave_to_stop(owner, keep=keep) for owner in owners
    )


def leave_to_stop(owner: WorkspaceRetentionOwner, *, keep: bool = False) -> bool:
    """Do what :func:`leave_claim_to_stop` does for a claim that is known."""
    if read_stop_hold(owner) is None:
        return False
    try:
        with _locked(owner):
            hold = read_stop_hold(owner)
            if hold is None:
                return False
            keep = keep or hold.owner_left == "keep"
            _write(owner, replace(hold, owner_left="keep" if keep else "release"))
    except Exception:  # noqa: BLE001 - the hold is there, whatever went wrong.
        pass
    return True


@contextmanager
def _locked(owner: WorkspaceRetentionOwner) -> Iterator[None]:
    """Keep the owner's last step and the end of a hold apart."""
    from sase.notification_gates.durability import file_lock

    path = Path(owner.artifacts_dir) / f"{PENDING_RETENTION_LOCATOR}.lock"
    with file_lock(path, timeout=_LOCK_TIMEOUT_SECONDS):
        yield


def _write(owner: WorkspaceRetentionOwner, hold: _StopHold) -> bool:
    return (
        write_pending_retention_identity(
            owner.artifacts_dir,
            workspace_num=owner.workspace_num,
            workflow=owner.workflow,
            cl_name=owner.cl_name,
            artifacts_timestamp=owner.artifacts_timestamp,
            pid=owner.pid,
            reason="stop",
            stop_hold=asdict(hold),
        )
        is not None
    )


def _clear(owner: WorkspaceRetentionOwner) -> None:
    clear_pending_retention_identity(owner.artifacts_dir, stop_hold=True)


__all__ = [
    "WORK_BEING_SAVED",
    "claim_owner",
    "current_claim",
    "end_stop_hold",
    "leave_claim_to_stop",
    "leave_to_stop",
    "lift_stop_hold",
    "place_stop_hold",
    "read_stop_hold",
]
