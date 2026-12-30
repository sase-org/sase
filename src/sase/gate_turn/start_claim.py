"""RUNNING-field claim moves made for a pending gate turn."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable

from sase.ace.hooks.processes import is_process_running
from sase.gate_turn.claims import GATE_WORKSPACE_CLAIM_WORKFLOW
from sase.gate_turn.log import append_gate_turn_log_text
from sase.running_field import (
    ClaimResult,
    WorkspaceClaim,
    claim_workspace,
    get_claimed_workspaces,
    release_workspace,
    transfer_workspace_claim,
)
from sase.turns.stop_hold import (
    WORK_BEING_SAVED,
    claim_owner,
    leave_claim_to_stop,
    read_stop_hold,
)


@dataclass(frozen=True)
class GateClaimMove:
    """Outcome of moving or releasing the creator's workspace claim."""

    result: ClaimResult
    creator_claim: WorkspaceClaim | None
    gate_pid: int | None
    workspace_policy: str


UpdateMetaFieldFn = Callable[[str, str, object], None]


def move_gate_turn_claim(
    project_file: str,
    workspace_num: int | None,
    *,
    creator_pid: int | None,
    artifacts_timestamp: str,
    cl_name: str | None,
    workspace_policy: str,
    creator_artifacts_timestamp: str | None = None,
) -> GateClaimMove:
    """Move or release the creator claim for a pending gate turn.

    Ownership is revalidated at the actual move. A claim whose PID matches
    the recorded creator is refused when its identity (artifacts timestamp
    / cl_name) no longer matches, regardless of whether that PID is still
    live. A stale row from a prior session cannot move on PID equality alone.
    """
    if workspace_num is None or workspace_num == 0 or creator_pid is None:
        return GateClaimMove(
            result=ClaimResult(True),
            creator_claim=None,
            gate_pid=None,
            workspace_policy=workspace_policy,
        )
    workspace_id = workspace_num
    creator_claim = _find_claim(
        project_file,
        workspace_num=workspace_id,
        pid=creator_pid,
    )
    if creator_claim is None:
        return GateClaimMove(
            result=ClaimResult(True),
            creator_claim=None,
            gate_pid=None,
            workspace_policy=workspace_policy,
        )
    if not _claim_still_owned_by_creator(
        creator_claim,
        creator_pid=creator_pid,
        creator_artifacts_timestamp=creator_artifacts_timestamp,
        creator_cl_name=cl_name,
    ):
        return GateClaimMove(
            result=ClaimResult(
                False,
                "workspace claim is no longer owned by the creating agent",
            ),
            creator_claim=creator_claim,
            gate_pid=None,
            workspace_policy=workspace_policy,
        )
    if workspace_policy == "release":
        result = release_workspace(
            project_file,
            workspace_id,
            creator_claim.workflow,
            creator_claim.cl_name,
            caller_tag="gate-turn-create",
            expected_pid=creator_pid,
            artifacts_timestamp=creator_claim.artifacts_timestamp,
        )
        return GateClaimMove(
            result=result,
            creator_claim=creator_claim,
            gate_pid=None,
            workspace_policy=workspace_policy,
        )

    result = transfer_workspace_claim(
        project_file,
        workspace_id,
        from_pid=creator_pid,
        to_pid=creator_pid,
        new_workflow=GATE_WORKSPACE_CLAIM_WORKFLOW,
        new_artifacts_timestamp=artifacts_timestamp,
        cl_name=cl_name,
        expected_from=creator_claim,
        caller_tag="gate-turn-create",
    )
    return GateClaimMove(
        result=result,
        creator_claim=creator_claim,
        gate_pid=creator_pid,
        workspace_policy=workspace_policy,
    )


def hold_gate_turn_claim_for_settlement(
    project_file: str,
    meta: dict[str, object],
    *,
    artifacts_dir: str | None,
    update_meta_field: UpdateMetaFieldFn,
    holder_pid: int | None = None,
) -> int | None:
    """Move a pending gate claim onto the live settling process, if possible."""
    if meta.get("gate_workspace_policy") == "release":
        return None
    workspace_num = _optional_int(meta.get("workspace_num"))
    creator_pid = _optional_int(meta.get("gate_creator_claim_pid"))
    if workspace_num is None or workspace_num == 0 or creator_pid is None:
        return None
    creator_claim = _find_claim(
        project_file,
        workspace_num=workspace_num,
        pid=creator_pid,
    )
    if creator_claim is None:
        return None
    owner = claim_owner(project_file, creator_claim)
    if owner is not None and read_stop_hold(owner) is not None:
        # The stop finishes with exactly this claim, so it must not move.
        return None
    holder = os.getpid() if holder_pid is None else holder_pid
    artifacts_timestamp = _settlement_artifacts_timestamp(artifacts_dir)
    result = transfer_workspace_claim(
        project_file,
        workspace_num,
        from_pid=creator_pid,
        to_pid=holder,
        new_workflow=GATE_WORKSPACE_CLAIM_WORKFLOW,
        new_artifacts_timestamp=artifacts_timestamp,
        cl_name=creator_claim.cl_name,
        caller_tag="gate-turn-settle-hold",
    )
    if not result.success:
        _append_settle_hold_failure_log(
            artifacts_dir,
            workspace_num=workspace_num,
            creator_pid=creator_pid,
            holder_pid=holder,
            error=result.error or "workspace claim transfer failed",
        )
        return None
    meta["gate_claim_holder_pid"] = holder
    if artifacts_dir is not None:
        update_meta_field(artifacts_dir, "gate_claim_holder_pid", holder)
    return holder


def restore_gate_turn_claim(
    project_file: str,
    *,
    move: GateClaimMove,
    cl_name: str | None,
    caller_tag: str = "gate-turn-restore",
) -> ClaimResult | None:
    """Restore the creator's exact original claim after a failed handoff."""
    claim = move.creator_claim
    if claim is None:
        return None
    if move.workspace_policy == "release":
        return claim_workspace(
            project_file,
            claim.workspace_num,
            claim.workflow,
            claim.pid,
            claim.cl_name,
            artifacts_timestamp=claim.artifacts_timestamp,
            pinned=claim.pinned,
            caller_tag=caller_tag,
        )
    if move.gate_pid is None:
        return None
    return transfer_workspace_claim(
        project_file,
        claim.workspace_num,
        from_pid=move.gate_pid,
        to_pid=claim.pid,
        new_workflow=claim.workflow,
        new_artifacts_timestamp=claim.artifacts_timestamp,
        cl_name=cl_name,
        caller_tag=caller_tag,
    )


def release_gate_turn_claim(
    meta: dict[str, object],
    project_name: str | None,
    *,
    artifacts_dir: str | None = None,
) -> str | None:
    """Release this gate turn's workspace claim, if it can be resolved.

    A ``workspace: "release"`` gate turn never held a claim -- it was
    released back to the free pool at creation time (``move_gate_turn_claim``)
    -- so releasing it again here would tear down whatever unrelated claim
    another agent has since taken on that workspace number.
    """
    if meta.get("gate_workspace_policy") == "release":
        return None
    workspace_num = meta.get("workspace_num")
    cl_name = meta.get("cl_name")
    if project_name:
        if isinstance(workspace_num, bool) or not isinstance(workspace_num, int | str):
            return None
        from sase.workflows.utils import get_project_file_path

        workspace_id = int(workspace_num)
        project_file = get_project_file_path(project_name)
        gate_timestamp = _settlement_artifacts_timestamp(artifacts_dir) or ""
        owner_pid = _gate_claim_owner_pid(
            project_file,
            meta,
            workspace_num=workspace_id,
            cl_name=str(cl_name) if isinstance(cl_name, str) else "",
            artifacts_timestamp=gate_timestamp,
        )
        if (
            artifacts_dir
            and owner_pid is not None
            and leave_claim_to_stop(project_file, workspace_id, owner_pid)
        ):
            _append_workspace_retention_log(
                artifacts_dir, f"workspace #{workspace_id} held: {WORK_BEING_SAVED}"
            )
            return None
        restored, restore_error = _restore_live_creator_claim(
            project_file,
            meta,
            workspace_num=workspace_id,
            artifacts_dir=artifacts_dir,
        )
        if restored:
            return restore_error
        if not artifacts_dir:
            return "gate retention requires its terminal artifacts directory"

        from sase.turns.workspace_retention import (
            WorkspaceRetentionOwner,
            discover_workspace_retention_repos,
            settle_stranded_workspace,
        )

        checkout_dir = _optional_str(meta.get("workspace_dir"))
        evidence_dir = _gate_evidence_artifacts_dir(artifacts_dir, meta)
        repos, origin_repo_ids = discover_workspace_retention_repos(
            evidence_dir,
            checkout_dir,
        )
        owner = WorkspaceRetentionOwner(
            project_file=project_file,
            workspace_num=workspace_id,
            workflow=GATE_WORKSPACE_CLAIM_WORKFLOW,
            cl_name=str(cl_name) if isinstance(cl_name, str) else "",
            artifacts_timestamp=gate_timestamp,
            pid=owner_pid or 0,
            artifacts_dir=artifacts_dir,
            checkout_dir=checkout_dir,
            repos=repos,
            origin_repo_ids=origin_repo_ids,
            session_id=_optional_str(meta.get("agent_session")),
            turn_id=_optional_str(meta.get("gate_id")),
            terminal_reason=(
                _optional_str(meta.get("gate_followup_error"))
                or _optional_str(meta.get("gate_state"))
                or "terminal gate without a same-workspace successor"
            ),
            evidence_artifacts_dir=evidence_dir,
            notify_on_retain=True,
        )
        try:
            retention = settle_stranded_workspace(owner)
        except Exception as exc:  # noqa: BLE001 - uncertainty must not release.
            _append_workspace_retention_log(
                artifacts_dir,
                f"retention decision failed; claim left untouched: {exc}",
            )
            return f"workspace retention decision failed: {exc}"
        if retention.disposition == "retain":
            _append_workspace_retention_log(
                artifacts_dir,
                f"workspace #{workspace_id} held: {retention.reason}",
            )
        elif retention.stale_attempt:
            _append_workspace_retention_log(
                artifacts_dir,
                f"workspace #{workspace_id} claim changed; settlement stood down",
            )
    return None


def _gate_claim_owner_pid(
    project_file: str,
    meta: dict[str, object],
    *,
    workspace_num: int,
    cl_name: str,
    artifacts_timestamp: str,
) -> int | None:
    """Return the recorded owner of this gate identity, never a loose row."""
    recorded = _optional_int(meta.get("gate_claim_holder_pid"))
    if recorded is not None:
        return recorded
    creator_pid = _optional_int(meta.get("gate_creator_claim_pid"))
    if creator_pid is not None:
        return creator_pid
    try:
        matches = [
            claim
            for claim in get_claimed_workspaces(project_file)
            if claim.workspace_num == workspace_num
            and claim.workflow == GATE_WORKSPACE_CLAIM_WORKFLOW
            and (claim.cl_name or "") == cl_name
            and (claim.artifacts_timestamp or "") == artifacts_timestamp
        ]
    except OSError:
        return None
    return matches[0].pid if len(matches) == 1 else None


def _gate_evidence_artifacts_dir(artifacts_dir: str, meta: dict[str, object]) -> str:
    """Use the creating session's durable baseline and custody records."""
    parent_timestamp = _optional_str(meta.get("parent_timestamp"))
    if parent_timestamp:
        return str(Path(artifacts_dir).parent / parent_timestamp)
    return artifacts_dir


def _append_workspace_retention_log(artifacts_dir: str, message: str) -> None:
    append_gate_turn_log_text(
        artifacts_dir,
        f"! workspace-retention: {message}\n",
    )


def _restore_live_creator_claim(
    project_file: str,
    meta: dict[str, object],
    *,
    workspace_num: int,
    artifacts_dir: str | None,
) -> tuple[bool, str | None]:
    creator_claim = _recorded_creator_claim(meta, workspace_num)
    if creator_claim is None or not _creator_pid_is_live(creator_claim.pid):
        return False, None

    move = GateClaimMove(
        result=ClaimResult(True),
        creator_claim=creator_claim,
        gate_pid=_optional_int(meta.get("gate_claim_holder_pid")) or creator_claim.pid,
        workspace_policy="inherit",
    )
    result = restore_gate_turn_claim(
        project_file,
        move=move,
        cl_name=creator_claim.cl_name,
        caller_tag="gate-turn-settle-restore",
    )
    _append_live_creator_restore_log(artifacts_dir, creator_claim, result)
    if result is not None and not result.success:
        return True, result.error or "workspace claim restore failed"
    return True, None


def _recorded_creator_claim(
    meta: dict[str, object],
    workspace_num: int,
) -> WorkspaceClaim | None:
    pid = _optional_int(meta.get("gate_creator_claim_pid"))
    workflow = _optional_str(meta.get("gate_creator_claim_workflow"))
    if pid is None or workflow is None:
        return None
    return WorkspaceClaim(
        workspace_num=workspace_num,
        workflow=workflow,
        cl_name=_creator_claim_cl_name(meta),
        pid=pid,
        artifacts_timestamp=_optional_str(
            meta.get("gate_creator_claim_artifacts_timestamp")
        ),
        pinned=meta.get("gate_creator_claim_pinned") is True,
    )


def _creator_claim_cl_name(meta: dict[str, object]) -> str | None:
    if "gate_creator_claim_cl_name" in meta:
        return _optional_str(meta.get("gate_creator_claim_cl_name"))
    return _optional_str(meta.get("cl_name"))


def _creator_pid_is_live(pid: int) -> bool:
    try:
        return is_process_running(pid)
    except (OSError, RuntimeError, ValueError):
        return False


def _append_live_creator_restore_log(
    artifacts_dir: str | None,
    claim: WorkspaceClaim,
    result: ClaimResult | None,
) -> None:
    if artifacts_dir is None:
        return
    outcome = "restored" if result is None or result.success else "restore failed"
    append_gate_turn_log_text(
        artifacts_dir,
        (
            f"! gate-turn-settle-restore: creator pid {claim.pid} is still "
            f"alive; {outcome} workspace #{claim.workspace_num} claim to "
            f"{claim.workflow}\n"
        ),
    )


def _append_settle_hold_failure_log(
    artifacts_dir: str | None,
    *,
    workspace_num: int,
    creator_pid: int,
    holder_pid: int,
    error: str,
) -> None:
    if artifacts_dir is None:
        return
    append_gate_turn_log_text(
        artifacts_dir,
        (
            "! gate-turn-settle-hold: could not transfer workspace "
            f"#{workspace_num} from creator pid {creator_pid} to settling "
            f"pid {holder_pid}: {error}\n"
        ),
    )


def _claim_still_owned_by_creator(
    claim: WorkspaceClaim,
    *,
    creator_pid: int,
    creator_artifacts_timestamp: str | None,
    creator_cl_name: str | None,
) -> bool:
    """Return whether *claim* is still the creating agent's workspace.

    A matching PID is not enough: after the original process exits, the
    kernel may reuse that PID for an unrelated occupant of the same
    workspace. Conflicting artifact or Patch identity refuses the move even
    when the recorded PID is dead.
    """
    if claim.pid != creator_pid:
        return False
    if claim.cl_name != creator_cl_name:
        return False
    if claim.artifacts_timestamp != creator_artifacts_timestamp:
        return False
    if not _creator_pid_is_live(creator_pid):
        return True
    return True


def _find_claim(
    project_file: str,
    *,
    workspace_num: int,
    pid: int,
) -> WorkspaceClaim | None:
    return next(
        (
            claim
            for claim in get_claimed_workspaces(project_file)
            if claim.workspace_num == workspace_num and claim.pid == pid
        ),
        None,
    )


def _settlement_artifacts_timestamp(artifacts_dir: str | None) -> str | None:
    if not artifacts_dir:
        return None
    name = Path(artifacts_dir).expanduser().name
    return name or None


def _optional_int(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int | str):
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


__all__ = [
    "GateClaimMove",
    "hold_gate_turn_claim_for_settlement",
    "move_gate_turn_claim",
    "release_gate_turn_claim",
    "restore_gate_turn_claim",
]
