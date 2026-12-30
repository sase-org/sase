"""End an automatic strand recovery that its bead no longer needs.

A recovery can wait in the runner queue for a long time, and the work it was
launched to save can be finished, taken up or handed on meanwhile. It then ends
as ``completed`` without starting, because nothing went wrong and its session's
waiters have nothing left to wait for.

Only the successor that the incident planned may stand down. A turn that follows
it inherits its lineage but is doing real work.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.agent.start_refusal import StartRefusedError
from sase.axe.run_agent_runner_bootstrap import RunnerBootstrap
from sase.axe.run_agent_runner_not_started import end_not_started
from sase.axe.run_agent_runner_state import RunnerRunState

if TYPE_CHECKING:
    from sase.bead.model import Issue

#: A wait on the recovery resolves, as it does for a skipped repeat slot.
STOOD_DOWN_OUTCOME = "completed"

_logger = logging.getLogger(__name__)


class StrandRecoveryNotNeededError(StartRefusedError):
    """The claim found that the bead behind a queued recovery was closed."""

    loop_outcome = STOOD_DOWN_OUTCOME

    def __init__(self, reason: str, beads_dir: Path) -> None:
        super().__init__(reason)
        self.reason = reason
        self.beads_dir = beads_dir


@dataclass(frozen=True, slots=True)
class StrandRecovery:
    """The bead that this run was launched to recover."""

    bead_id: str
    known_close_event: str | None
    """The close that was in force when a person launched it on purpose."""

    def closed_reason(self, issue: Issue) -> str | None:
        """Say that *issue* was closed since the launch, or return ``None``."""
        from sase.bead.model import Status

        if issue.status is not Status.CLOSED:
            return None
        if self.known_close_event and issue.close_event_id in (
            None,
            self.known_close_event,
        ):
            return None
        how = "" if issue.resolution is None else f" ({issue.resolution.value})"
        return f"{self.bead_id} was closed{how} while this recovery was queued"


def strand_recovery(
    state: RunnerRunState, bootstrap: RunnerBootstrap
) -> StrandRecovery | None:
    """Return what this run recovers, or ``None`` when it is not a recovery."""
    meta = bootstrap.agent_meta
    lineage = meta.get("escalation_lineage")
    if not isinstance(lineage, Mapping) or lineage.get("trigger") != "strand":
        return None
    incident_id = _text(lineage.get("incident_id"))
    bead_id = _text(bootstrap.info.bead_id) or _text(meta.get("launch_bead_id"))
    if incident_id is None or bead_id is None or not state.agent_name:
        return None
    try:
        from sase.agent.escalation_ledger import incident_by_id
        from sase.agent.strand_escalation_launch import is_planned_strand_successor

        # A failed incident counts too: the chop can give a slow launch up.
        incident = incident_by_id(incident_id)
        if incident is None or not is_planned_strand_successor(
            incident, agent_name=state.agent_name, bead_id=bead_id
        ):
            return None
    except Exception:  # noqa: BLE001 - an unproven recovery starts as usual.
        _logger.warning("Could not read strand incident %s", incident_id, exc_info=True)
        return None
    return StrandRecovery(bead_id, _text(meta.get("launch_bead_close_event")))


def end_unneeded_recovery(state: RunnerRunState, bootstrap: RunnerBootstrap) -> bool:
    """End *state*'s run if it recovers a bead that needs no recovery.

    Returns whether it ended. Anything short of proof lets the recovery go on
    to its claim, which reads the newest bead store.
    """
    recovery = strand_recovery(state, bootstrap)
    if recovery is None or not state.project_name:
        return False
    try:
        reason = _not_needed_reason(
            recovery, state.project_name, own_artifacts_dir=state.artifacts_dir
        )
    except Exception:  # noqa: BLE001 - see the docstring.
        _logger.warning(
            "Could not check whether %s still needs its recovery; starting anyway",
            recovery.bead_id,
            exc_info=True,
        )
        return False
    if reason is None:
        return False
    stand_down(state, bootstrap, reason)
    return True


def stand_down(state: RunnerRunState, bootstrap: RunnerBootstrap, reason: str) -> None:
    """End *state*'s run as a recovery that was not needed."""
    end_not_started(
        state,
        bootstrap,
        outcome=STOOD_DOWN_OUTCOME,
        reason=reason,
        strand_stood_down=True,
    )


def _not_needed_reason(
    recovery: StrandRecovery, project: str, *, own_artifacts_dir: str
) -> str | None:
    """Return why the bead needs no recovery, or ``None``."""
    from sase.bead.store_locator import canonical_beads_dir_for_project
    from sase.core.bead_read_facade import show

    beads_dir = canonical_beads_dir_for_project(project)
    if beads_dir is None:
        return None
    closed = recovery.closed_reason(show(beads_dir, recovery.bead_id))
    if closed is not None:
        return closed

    from sase.bead.stranded_facts import collect_stranded_work_input
    from sase.core.stranded_work_facade import reduce_stranded_work

    facts = collect_stranded_work_input(project, bead_ids=(recovery.bead_id,))
    _leave_out_run(facts, own_artifacts_dir)
    verdict = next(
        (
            item
            for item in reduce_stranded_work(facts).verdicts
            if item.bead_id == recovery.bead_id
        ),
        None,
    )
    # No verdict means that the bead is no candidate, which proves nothing.
    if verdict is None:
        return None
    if verdict.state == "owned":
        how = f" ({verdict.reason})" if verdict.reason else ""
        return (
            f"{verdict.owner or 'another agent'}{how} already has {recovery.bead_id}, "
            "so this recovery is not needed"
        )
    if verdict.state == "delegated":
        return (
            f"{recovery.bead_id} was handed on to {', '.join(verdict.delegates)}, "
            "so this recovery is not needed"
        )
    return None


def _leave_out_run(facts: dict[str, Any], artifacts_dir: str) -> None:
    """Drop this run's own member, so that it does not count as an owner.

    Other queued members of its session still do.
    """
    own = Path(artifacts_dir).resolve()
    for bead in facts["beads"]:
        bead["members"] = [
            member
            for member in bead["members"]
            if Path(str(member["artifact_dir"])).resolve() != own
        ]


def _text(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


__all__ = [
    "StrandRecovery",
    "StrandRecoveryNotNeededError",
    "end_unneeded_recovery",
    "stand_down",
    "strand_recovery",
]
