"""Stage-specific bead-state commits, one per bead lifecycle event."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead._sync_git_write import commit_bead_state

if TYPE_CHECKING:
    from sase.workspace_provider.ownership import OperationContext


def commit_bead_claim(
    beads_dir: Path,
    bead_id: str,
    agent_name: str,
    *,
    already_locked: bool = False,
    mutation_origin: str = "user",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit a waiting claim locally for post-lock lifecycle publication."""
    return commit_bead_state(
        beads_dir,
        message=f"chore(beads): claim {bead_id} for {agent_name}",
        auto_commit_type="beads",
        op_prefix="bead.claim",
        already_locked=already_locked,
        mutation_origin=mutation_origin,
        operation_context=operation_context,
    )


def commit_bead_claim_release(
    beads_dir: Path,
    bead_id: str,
    agent_name: str,
    *,
    already_locked: bool = False,
    mutation_origin: str = "user",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit a waiting-claim release for post-lock lifecycle publication."""
    return commit_bead_state(
        beads_dir,
        message=f"chore(beads): release claim on {bead_id} from {agent_name}",
        auto_commit_type="beads",
        op_prefix="bead.claim_release",
        already_locked=already_locked,
        mutation_origin=mutation_origin,
        operation_context=operation_context,
    )


def commit_bead_claim_reconciliation(
    beads_dir: Path,
    *,
    already_locked: bool = False,
    mutation_origin: str = "user",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit every claim transition from one reconciliation pass."""
    return commit_bead_state(
        beads_dir,
        message="chore(beads): reconcile bead claims",
        auto_commit_type="beads",
        op_prefix="bead.claim_reconcile",
        already_locked=already_locked,
        mutation_origin=mutation_origin,
        operation_context=operation_context,
    )


def commit_external_issue_mirror(
    beads_dir: Path,
    project: str,
    *,
    already_locked: bool = False,
    mutation_origin: str = "user",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit every bead created, noted, closed, or reopened by one issue mirror pass."""
    return commit_bead_state(
        beads_dir,
        message=f"chore(beads): mirror external issues for {project}",
        auto_commit_type="beads",
        op_prefix="bead.external_issue_mirror",
        already_locked=already_locked,
        mutation_origin=mutation_origin,
        operation_context=operation_context,
    )


def commit_epic_graph_checkpoint(
    beads_dir: Path,
    epic_id: str,
    *,
    already_locked: bool = False,
) -> bool:
    """Commit the complete epic graph before any worker can be spawned.

    Returns False for benign no-op cases: no git repo, no bead state, or no
    staged bead-state change after adding the store.  Callers that require
    detached workers to observe the checkpoint must separately publish the
    resulting revision.
    """
    return commit_bead_state(
        beads_dir,
        message=f"chore(beads): checkpoint approved epic graph {epic_id}",
        auto_commit_type="beads",
        op_prefix="bead.graph_checkpoint",
        already_locked=already_locked,
    )


def commit_task_work_launch(
    beads_dir: Path,
    task_id: str,
    *,
    already_locked: bool = False,
) -> bool:
    """Commit a task bead's in-progress assignment before its worker spawns."""
    return commit_bead_state(
        beads_dir,
        message=f"chore(beads): checkpoint task work launch {task_id}",
        auto_commit_type="beads",
        op_prefix="bead.task_work_launch",
        already_locked=already_locked,
    )


def commit_failed_work_launch_recovery(
    beads_dir: Path,
    epic_id: str,
    *,
    already_locked: bool = False,
) -> bool:
    """Commit restored state after an epic launcher spawned no agents."""
    return commit_bead_state(
        beads_dir,
        message=f"chore(beads): recover failed work launch {epic_id}",
        auto_commit_type="beads",
        op_prefix="bead.work_launch_recovery",
        already_locked=already_locked,
    )


def commit_saved_work_note(beads_dir: Path, bead_ids: Sequence[str]) -> bool:
    """Commit where a launch that did not go through saved earlier work."""
    return commit_bead_state(
        beads_dir,
        message=f"chore(beads): note saved work on {', '.join(bead_ids)}",
        auto_commit_type="beads",
        op_prefix="bead.saved_work_note",
        already_locked=False,
    )


def commit_epic_creation_rollback(
    beads_dir: Path,
    epic_id: str,
    *,
    already_locked: bool = False,
) -> bool:
    """Commit removal of an unlaunched deterministic epic graph."""
    return commit_bead_state(
        beads_dir,
        message=f"chore(beads): rollback deterministic epic creation {epic_id}",
        auto_commit_type="beads",
        op_prefix="bead.graph_rollback",
        already_locked=already_locked,
    )


def commit_recovery_records(
    beads_dir: Path,
    *,
    message: str,
    already_locked: bool = False,
    mutation_origin: str = "machine",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit recovery activation or claim files for post-lock publication."""
    return commit_bead_state(
        beads_dir,
        message=message,
        auto_commit_type="beads",
        op_prefix="bead.recovery",
        already_locked=already_locked,
        mutation_origin=mutation_origin,
        operation_context=operation_context,
    )


def commit_failed_close_recovery(
    beads_dir: Path,
    run_id: str,
    *,
    already_locked: bool = False,
    mutation_origin: str = "user",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit a failed-close recovery for local post-lock lifecycle publication."""
    return commit_bead_state(
        beads_dir,
        message=f"chore(beads): recover failed-run closes for {run_id}",
        auto_commit_type="beads",
        op_prefix="bead.failed_close_recovery",
        already_locked=already_locked,
        mutation_origin=mutation_origin,
        operation_context=operation_context,
    )


def commit_commit_expectation_note(
    beads_dir: Path,
    bead_id: str,
    *,
    already_locked: bool = False,
    mutation_origin: str = "user",
    operation_context: OperationContext | None = None,
) -> bool:
    """Commit a host-written ``NO COMMIT`` note for post-lock publication."""
    return commit_bead_state(
        beads_dir,
        message=f"chore(beads): note no-commit outcome on {bead_id}",
        auto_commit_type="beads",
        op_prefix="bead.commit_expectation_note",
        already_locked=already_locked,
        mutation_origin=mutation_origin,
        operation_context=operation_context,
    )
