"""Submit one eligible epic's re-arm proc for the ``epic_rearm`` job."""

from __future__ import annotations

from sase.bead.recovery_submit import (
    OUTCOME_ABORTED,
    OUTCOME_CONSUMED,
    OUTCOME_REPLAYED,
    OUTCOME_SUBMITTED,
    RecoverySubmission,
    default_owner_machine,
    submit_rearm_launch,
)
from sase.scripts._epic_rearm_notices import failure_dedup_key, post_failure_notice
from sase.scripts._epic_rearm_outcomes import fail_epic, post_rearm
from sase.scripts._epic_rearm_pass import SETTLED_REARMED, RearmPass
from sase.scripts._epic_rearm_scan import EpicGroup
from sase.scripts._epic_recovery_activation import (
    ProjectActivation,
    project_activation,
)

_DEFERRALS_BEFORE_FAILURE_NOTICE = 10
#: Aborts that may clear on a later pass; anything else is a failure.
_TRANSIENT_ABORT_PREFIXES = ("guard_refused:", "no_launch_permit:")


def _defer(run: RearmPass, group: EpicGroup, reason: str) -> None:
    """Count a transient refusal; the tenth in a row also posts one notice."""
    run.counts.deferred += 1
    run.counts.warnings.append(f"{group.project}/{group.epic_id}: deferred: {reason}")
    if run.dry_run:
        return
    key = run.key(group)
    run.state.deferrals[key] = run.state.deferrals.get(key, 0) + 1
    if run.state.deferrals[key] >= _DEFERRALS_BEFORE_FAILURE_NOTICE:
        run.notify(
            failure_dedup_key(group.project, group.epic_id, run.boot_id),
            post_failure_notice,
            run.notice_target(group),
            reason=(
                f"{run.state.deferrals[key]} consecutive passes deferred the "
                f"re-arm; last: {reason}"
            ),
        )


def _activation(run: RearmPass, project: str) -> ProjectActivation:
    cached = run.activations.get(project)
    if cached is None:
        from sase.bead.store_locator import canonical_beads_dir_for_project

        try:
            beads_dir = canonical_beads_dir_for_project(project)
        except Exception:  # noqa: BLE001 - reported as unavailable below.
            beads_dir = None
        cached = project_activation(project, beads_dir, now=run.now)
        run.activations[project] = cached
    return cached


def submit_epic(run: RearmPass, group: EpicGroup) -> None:
    """Submit (or find) one eligible epic's re-arm proc and record it."""
    key = run.key(group)
    inspected, newly_armed, error = _activation(run, group.project)
    if newly_armed:
        run.counts.deferred += 1
        return
    if error or inspected is None:
        fail_epic(run, group, f"recovery activation: {error}")
        return
    run.submissions += 1
    submission: RecoverySubmission = submit_rearm_launch(
        group.project,
        group.epic_id,
        boot_id=run.boot_id,
        owner_machine=default_owner_machine(),
    )
    if submission.outcome in {OUTCOME_SUBMITTED, OUTCOME_REPLAYED, OUTCOME_CONSUMED}:
        if submission.outcome == OUTCOME_SUBMITTED:
            run.counts.submitted += 1
        else:
            run.counts.consumed += 1
        run.state.deferrals.pop(key, None)
        run.settle(group, SETTLED_REARMED, proc_id=submission.proc_id)
        post_rearm(run, group, run.state.settled[key])
        return
    detail = submission.diagnostic or submission.reason
    if submission.outcome == OUTCOME_ABORTED and submission.reason.startswith(
        _TRANSIENT_ABORT_PREFIXES
    ):
        _defer(run, group, detail)
        return
    if submission.outcome != OUTCOME_ABORTED:
        detail = f"unexpected submission outcome {submission.outcome!r} ({detail})"
    fail_epic(run, group, detail)
