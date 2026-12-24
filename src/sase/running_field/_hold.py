"""Pinning an existing workspace claim so a failed run keeps its workspace."""

import os
from dataclasses import replace

from sase.ace.patch import patch_lock, write_patch_atomic
from sase.core.agent_launch_claims import plan_pin_workspace_claim_from_content
from sase.logs.workspace_claim_ledger import record_running_field_mutation
from sase.running_field._model import ClaimResult, WorkspaceClaim


def hold_workspace_claim(
    project_file: str,
    workspace_num: int,
    workflow: str,
    cl_name: str,
    artifacts_timestamp: str,
    caller_tag: str | None = None,
    *,
    expected_pid: int | None = None,
) -> ClaimResult:
    """Atomically pin the existing workspace claim for a failed agent run.

    The matching RUNNING row is rewritten in place under one ProjectSpec lock
    so readers can never observe the workspace as available. Existing claim
    ownership metadata, including the PID, is preserved. When ``expected_pid``
    is set, a mismatched or replaced claim is a no-op. A claim that is
    already pinned succeeds without a write or a claim-ledger row.
    """
    if not os.path.exists(project_file):
        return ClaimResult(
            success=False,
            error=f"project file does not exist: {project_file}",
        )

    try:
        with patch_lock(project_file):
            with open(project_file, encoding="utf-8") as f:
                content = f.read()

            owner: dict[str, object] = {
                "workspace_num": workspace_num,
                "workflow": workflow,
                "cl_name": cl_name or "",
                "artifacts_timestamp": artifacts_timestamp or "",
            }
            if expected_pid is not None:
                owner["pid"] = expected_pid
            plan = plan_pin_workspace_claim_from_content(content, owner)
            outcome = dict(plan["outcome"])
            claim_pid = outcome.get("pid")
            claim_pid_int = int(claim_pid) if isinstance(claim_pid, int) else None
            if not bool(outcome["success"]):
                reason = outcome.get("error") or (
                    f"workspace #{workspace_num} claim for {workflow}/{cl_name} "
                    f"at {artifacts_timestamp} was not found"
                )
                record_running_field_mutation(
                    operation="hold",
                    project_file=project_file,
                    workspace_num=workspace_num,
                    success=False,
                    before_content=content,
                    workflow=workflow,
                    cl_name=cl_name,
                    artifacts_timestamp=artifacts_timestamp,
                    claim_pid=claim_pid_int,
                    error=str(reason),
                    caller_tag=caller_tag,
                )
                return ClaimResult(success=False, error=str(reason))
            if not bool(plan.get("changed")):
                # Already pinned: nothing mutated, so the ledger gets no row.
                # Retention re-holds every pinned claim on each pass, and a
                # no-op row per pass drowned the real mutations.
                return ClaimResult(success=True)

            new_content = str(plan["content"])
            write_patch_atomic(
                project_file,
                new_content,
                f"Hold workspace #{workspace_num} for failed agent run",
            )
            record_running_field_mutation(
                operation="hold",
                project_file=project_file,
                workspace_num=workspace_num,
                success=True,
                before_content=content,
                after_content=new_content,
                workflow=workflow,
                cl_name=cl_name,
                artifacts_timestamp=artifacts_timestamp,
                claim_pid=claim_pid_int,
                caller_tag=caller_tag,
            )
            return ClaimResult(success=True)
    except (OSError, BlockingIOError) as exc:
        return ClaimResult(success=False, error=repr(exc))


def unpin_workspace_claim(
    project_file: str,
    workspace_num: int,
    workflow: str,
    cl_name: str,
    artifacts_timestamp: str,
    *,
    expected_pid: int,
    caller_tag: str | None = None,
) -> ClaimResult:
    """Undo :func:`hold_workspace_claim` for one exact claim.

    The claim itself stays. A missing or replaced claim is a no-op and fails.
    A claim that is not pinned succeeds without a write or a ledger row.
    """
    try:
        with patch_lock(project_file):
            with open(project_file, encoding="utf-8") as f:
                content = f.read()
            lines = content.split("\n")
            wanted = (workspace_num, workflow, cl_name, artifacts_timestamp)
            index, claim = _find_claim_line(lines, (*wanted, expected_pid))
            if claim is None:
                return ClaimResult(
                    success=False,
                    error=f"workspace #{workspace_num} has no such claim any more",
                )
            if not claim.pinned:
                return ClaimResult(success=True)
            lines[index] = replace(
                claim,
                pinned=False,
                suffix_fields=tuple(
                    field for field in claim.suffix_fields if field != "PINNED"
                ),
            ).to_line()
            new_content = "\n".join(lines)
            write_patch_atomic(
                project_file, new_content, f"Unpin workspace #{workspace_num}"
            )
            record_running_field_mutation(
                operation="unpin",
                project_file=project_file,
                workspace_num=workspace_num,
                success=True,
                before_content=content,
                after_content=new_content,
                workflow=workflow,
                cl_name=cl_name,
                artifacts_timestamp=artifacts_timestamp,
                claim_pid=expected_pid,
                caller_tag=caller_tag,
            )
            return ClaimResult(success=True)
    except (OSError, BlockingIOError) as exc:
        return ClaimResult(success=False, error=repr(exc))


def _find_claim_line(
    lines: list[str], wanted: tuple[int, str, str, str, int]
) -> tuple[int, WorkspaceClaim | None]:
    """Return the RUNNING row that names exactly this claim, and its index."""
    in_running_field = False
    for index, line in enumerate(lines):
        if line.startswith("RUNNING:"):
            in_running_field = True
        elif not line.startswith("  "):
            in_running_field = False
        elif in_running_field and (claim := WorkspaceClaim.from_line(line)):
            if wanted == (
                claim.workspace_num,
                claim.workflow,
                claim.cl_name or "",
                claim.artifacts_timestamp or "",
                claim.pid,
            ):
                return index, claim
    return -1, None
