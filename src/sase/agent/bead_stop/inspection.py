"""Say what is left of the agents behind a canceled bead, without touching them."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path

from sase.agent import bead_cancel
from sase.agent.bead_stop.commits import landed_commits
from sase.agent.bead_stop.late_beads import find_late_beads
from sase.agent.bead_stop.report import (
    AgentOutcome,
    AgentState,
    BeadAgent,
    BeadAgentsReport,
)
from sase.agent.bead_stop.targets import (
    EpicLaunchTarget,
    LaunchTarget,
    TargetScan,
    TurnTarget,
    find_targets,
)
from sase.agent.bead_stop.turn_facts import CREATING_AN_EPIC, TurnFacts

_LEFT_ALONE_REASONS = {
    "hijacked": "a person took it over",
    "keep_agents": "the bead was canceled with its agents kept",
    "launched_after_cancel": "it was launched after the cancel",
    "not_canceled_by_person": "no person canceled the bead",
}


def inspect_bead_agents(
    project: str, bead_ids: Iterable[str], *, beads_dir: Path | None = None
) -> BeadAgentsReport:
    """Return every agent behind the canceled *bead_ids*, as things are now.

    Covers the beads below them too. Takes full bead IDs and the project's
    directory name. Pass *beads_dir* to read the store the caller just wrote.
    Sends no signal, writes no marker or claim and takes no snapshot.
    """
    wanted = tuple(dict.fromkeys(bead_ids))
    if not bead_cancel.cancel_stops_agents():
        return BeadAgentsReport(project, wanted, disabled=True)
    return describe(project, wanted, find_targets(project, wanted, beads_dir=beads_dir))


def preview_bead_agents(
    project: str, bead_ids: Iterable[str], *, beads_dir: Path | None = None
) -> BeadAgentsReport:
    """Return whom it would stop if a person canceled *bead_ids* now.

    The agents to be stopped are ``still_running`` in the report. Changes nothing,
    like :func:`inspect_bead_agents`.
    """
    wanted = tuple(dict.fromkeys(bead_ids))
    if not bead_cancel.cancel_stops_agents():
        return BeadAgentsReport(project, wanted, disabled=True)
    scan = find_targets(project, wanted, beads_dir=beads_dir, as_if_canceled=True)
    return describe(project, wanted, scan)


def describe(
    project: str, bead_ids: tuple[str, ...], scan: TargetScan
) -> BeadAgentsReport:
    """Return the report for one look that was already taken."""
    agents = []
    gaps = list(scan.gaps)
    for target in scan.targets:
        agent = describe_target(target)
        if _is_covered(target):
            identity = target.turn.identity
            try:
                commits = landed_commits(
                    identity.artifacts_dir, target.turn.meta, project
                )
            except ValueError as exc:
                gaps.append(str(exc))
            else:
                agent = replace(agent, commits=commits)
        agents.append(agent)
    agents.extend(_describe_launch(target) for target in scan.launches)
    agents.extend(_describe_epic_launch(target) for target in scan.epic_launches)
    return BeadAgentsReport(
        project,
        bead_ids,
        agents=tuple(agents),
        elsewhere=scan.elsewhere,
        late_beads=find_late_beads(scan, agents, complete=not gaps),
        gaps=tuple(gaps),
    )


def describe_target(target: TurnTarget) -> BeadAgent:
    """Return the report entry for one turn from its facts and verdict."""
    turn, verdict = target.turn, target.verdict
    state, outcome, reason = standing(target)
    work = turn.saved_work
    return BeadAgent(
        key=turn.identity.artifacts_dir,
        name=turn.name,
        project=turn.identity.project,
        state=state,
        outcome=outcome,
        launch_bead_id=verdict.bead_id,
        canceled_bead_id=verdict.canceled_bead_id,
        close_event_id=verdict.close_event_id,
        reason=reason,
        survivor_pids=_survivors(turn),
        saved=() if work is None else work.repos,
        save_errors=() if work is None else work.errors,
        retained_workspace=turn.retained_workspace,
    )


def _survivors(turn: TurnFacts) -> tuple[int, ...]:
    """Return the processes that outlived the turn, or the last try to stop it."""
    pids = set(turn.stop.survivor_pids if turn.stop and turn.stopping else ())
    if turn.settled and turn.alive and turn.identity.pid is not None:
        pids.add(turn.identity.pid)
    return tuple(sorted(pids))


def _describe_launch(target: LaunchTarget) -> BeadAgent:
    """Return the report entry for one queued launch."""
    launch, verdict = target.launch, target.verdict
    outcome: AgentOutcome = "running"
    reason: str | None = launch.standing
    if verdict.reason == "settled":
        outcome = _ending(reason, verdict.canceled_bead_id)
    elif verdict.kind == "leave_alone":
        outcome = "left_alone"
        reason = _LEFT_ALONE_REASONS.get(verdict.reason or "", verdict.reason)
    return BeadAgent(
        key=launch.key,
        name=launch.name,
        project=launch.project,
        state=launch.state,
        outcome=outcome,
        launch_bead_id=verdict.bead_id,
        canceled_bead_id=verdict.canceled_bead_id,
        close_event_id=verdict.close_event_id,
        reason=reason,
    )


def _describe_epic_launch(target: EpicLaunchTarget) -> BeadAgent:
    """Return the report entry for an epic that a background process creates."""
    launch, verdict = target.launch, target.verdict
    return BeadAgent(
        key=launch.key,
        name=launch.name,
        project=launch.project,
        state="epic_launch",
        outcome="finishing",
        launch_bead_id=verdict.bead_id,
        canceled_bead_id=verdict.canceled_bead_id,
        close_event_id=verdict.close_event_id,
        reason=CREATING_AN_EPIC,
    )


def _ending(reason: str | None, canceled_bead_id: str | None) -> AgentOutcome:
    """Return whether something that is over was stopped by the cancel."""
    stopped = bead_cancel.names_canceled_bead(reason, canceled_bead_id or "")
    return "stopped" if stopped else "ended"


def standing(target: TurnTarget) -> tuple[AgentState, AgentOutcome, str | None]:
    """Return where a turn stands, what the cancel means for it, and why."""
    turn, verdict = target.turn, target.verdict
    if verdict.kind == "not_covered":
        return turn.state, "left_alone", "its bead is not canceled any more"
    if verdict.reason == "settled":
        outcome = _ending(turn.end_reason, verdict.canceled_bead_id)
        return turn.state, outcome, turn.cleanup or turn.end_reason
    if verdict.kind == "leave_alone":
        reason = _LEFT_ALONE_REASONS.get(verdict.reason or "", verdict.reason)
        if not turn.settled:
            return turn.state, "left_alone", reason
        # Its cleanup, if any, is not this cancel's to finish.
        return "ended", "left_alone" if turn.hijacked else "ended", reason
    if verdict.kind == "let_finish":
        return "finishing", "finishing", "it is already finishing"
    if turn.may_finish is not None:
        return turn.state, "finishing", turn.may_finish
    if turn.stopping:
        return turn.state, "running", "it was told to stop and is not gone yet"
    return turn.state, "running", None


def _is_covered(target: TurnTarget) -> bool:
    """Return whether the cancel covers the turn, so its commits count."""
    return target.verdict.kind != "leave_alone" or target.verdict.reason == "settled"


__all__ = [
    "describe",
    "describe_target",
    "inspect_bead_agents",
    "preview_bead_agents",
    "standing",
]
