"""Claim the workspace of an agent process that was just created."""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import TYPE_CHECKING

from sase.core.paths import sase_projects_dir

if TYPE_CHECKING:
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.core.agent_launch_wire import AgentLaunchPreparedWire
    from sase.running_field import WorkspaceClaim


def workspace_claimer(
    prepared: AgentLaunchPreparedWire,
    *,
    timer: LaunchTimingRecorder,
    timestamp: str,
    workspace_dir: str,
    workflow_name: str,
    project_name: str,
    cl_name: str,
    agent_name: str | None,
    expected_from: WorkspaceClaim | None = None,
) -> Callable[[int], bool]:
    """Return the callback that claims the workspace for a child's PID.

    A transfer moves exactly *expected_from*, if that is given, and otherwise
    the claim of the process that the request names.

    The claim functions are imported here, before the child exists, so an
    import that fails cannot leave a process behind.

    The callback raises ``WorkspaceClaimError`` if the claim or transfer fails.
    """
    from sase.artifacts import convert_timestamp_to_artifacts_format
    from sase.running_field import (
        WorkspaceClaimError,
        claim_workspace,
        transfer_workspace_claim,
    )

    def _claim_or_prepare_home_project(pid: int) -> bool:
        claim_request = prepared.claim_request
        if claim_request is None:
            _prepare_home_project()
            return True

        artifacts_timestamp = convert_timestamp_to_artifacts_format(timestamp)
        claim_num = claim_request.workspace_num
        if claim_request.transfer_from_pid is not None:
            result = transfer_workspace_claim(
                claim_request.project_file,
                claim_num,
                from_pid=claim_request.transfer_from_pid,
                to_pid=pid,
                new_workflow=claim_request.workflow_name,
                new_artifacts_timestamp=artifacts_timestamp,
                cl_name=claim_request.cl_name,
                caller_tag=(
                    "retry-transfer" if expected_from is None else "restart-return"
                ),
                expected_from=expected_from,
            )
            if not result.success:
                timer.finish(outcome="claim_failed")
                raise WorkspaceClaimError(
                    f"Failed to transfer workspace #{claim_num} from "
                    f"pid {claim_request.transfer_from_pid}: "
                    f"{result.error or 'unknown reason'}",
                    workspace_num=claim_num,
                )
        else:
            result = claim_workspace(
                claim_request.project_file,
                claim_num,
                claim_request.workflow_name,
                pid,
                claim_request.cl_name,
                artifacts_timestamp=artifacts_timestamp,
                caller_tag="spawn-claim",
            )
            if not result.success:
                timer.finish(outcome="claim_failed")
                raise WorkspaceClaimError(
                    f"Failed to claim workspace #{claim_num}: "
                    f"{result.error or 'unknown reason'}",
                    workspace_num=claim_num,
                )
        _record_workspace_occupant(
            workspace_dir,
            pid=pid,
            workflow_name=workflow_name,
            project_name=project_name,
            workspace_num=claim_num,
            artifacts_timestamp=artifacts_timestamp,
            agent_name=agent_name,
            cl_name=cl_name,
        )
        return True

    def _claim(pid: int) -> bool:
        # Claim workspace so agent appears in Agents tab while running.
        # For deferred-workspace agents (%wait), claim with workspace_num=0
        # so the agent appears in the TUI but doesn't reserve a real workspace.
        # For retry spawns, transfer an existing claim atomically so the slot
        # stays continuously held across the parent->child handoff.
        with timer.stage("workspace_claim"):
            return _claim_or_prepare_home_project(pid)

    return _claim


def _record_workspace_occupant(
    workspace_dir: str,
    *,
    pid: int,
    workflow_name: str,
    project_name: str,
    workspace_num: int,
    artifacts_timestamp: str,
    agent_name: str | None,
    cl_name: str,
) -> None:
    """Name the claim's new holder in the checkout it claimed."""
    # Skip the primary checkout / deferred placeholder (#0, legacy #1):
    # markers and occupant records are only meaningful for managed,
    # claim-backed checkouts (see write_marker's identical exemption).
    if workspace_num <= 1:
        return
    # Best-effort: written at the same funnel that owns the RUNNING-field
    # claim/transfer, so a live occupant record always names the current
    # legitimate holder by the time any destructive prep checks it.
    from sase.workspace_provider.occupant import (
        new_occupant_record,
        write_occupant_record,
    )

    write_occupant_record(
        workspace_dir,
        new_occupant_record(
            pid=pid,
            workflow=workflow_name,
            project=project_name,
            workspace_num=workspace_num,
            artifacts_timestamp=artifacts_timestamp,
            agent_name=agent_name,
            cl_name=cl_name,
        ),
    )


def _prepare_home_project() -> None:
    """Ensure the home project's directory and spec file exist."""
    from sase.ace.patch.project_spec_path import (
        active_project_spec_filename,
        legacy_active_project_spec_filename,
    )

    home_project_dir = str(sase_projects_dir() / "home")
    os.makedirs(home_project_dir, exist_ok=True)
    canonical_home = os.path.join(
        home_project_dir, active_project_spec_filename("home")
    )
    legacy_home = os.path.join(
        home_project_dir, legacy_active_project_spec_filename("home")
    )
    # Treat the legacy `.gp` file as satisfying the existence check so
    # users mid-migration are not forced through a one-shot rename.
    if not os.path.exists(canonical_home) and not os.path.exists(legacy_home):
        with open(canonical_home, "w", encoding="utf-8") as f:
            f.write("")
