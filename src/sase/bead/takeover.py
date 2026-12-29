"""Decide whether an agent may have a bead that another agent holds.

Every place that has to know asks :func:`check_bead_takeover`: the launch, the
runner's claim, and an agent that claims a bead while it runs. The rule itself
is ``bead_takeover`` in ``sase-core``; this module gathers its facts.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from pathlib import Path

from sase.bead._stranded_facts_beads import SETTLE_GRACE_SECONDS, payload_for_snapshot
from sase.bead._stranded_facts_snapshot import read_stranded_snapshot
from sase.bead.force_reuse import same_current_owner_agent_name
from sase.bead.model import Issue, Status
from sase.bead.takeover_unpublished import with_unpublished_takeover
from sase.core.bead_takeover_facade import (
    BeadTakeoverDecision,
    evaluate_bead_takeover,
)
from sase.core.stranded_work_facade import StrandedWorkVerdict, reduce_stranded_work

_HELD_STATUSES = frozenset({Status.IN_PROGRESS, Status.CLAIMED})


@dataclass(frozen=True, slots=True)
class BeadClaimer:
    """The agent that wants the bead, and the session it belongs to."""

    agent_name: str | None
    session: str | None = None

    def is_agent(self, name: str) -> bool:
        """Return whether *name* is this agent, or a member of its session."""
        own = [item for item in (self.agent_name, self.session) if item]
        if any(same_current_owner_agent_name(name, item) for item in own):
            return True
        base = session_of(name)
        return base is not None and any(
            same_current_owner_agent_name(base, item)
            for item in (self.session, session_of(self.agent_name))
            if item
        )


@dataclass(frozen=True, slots=True)
class BeadTakeoverCheck:
    """The rule's answer, with the facts that a message about it needs."""

    issue: Issue
    decision: BeadTakeoverDecision
    verdict: StrandedWorkVerdict | None = None
    owner_machine: str | None = None

    @property
    def allowed(self) -> bool:
        return self.decision.action == "takeover"

    @property
    def refused(self) -> bool:
        return self.decision.action == "refuse"


def session_of(name: str | None) -> str | None:
    """Return the session that a ``<session>--<member>`` name belongs to."""
    from sase.plan_chain import AGENT_SESSION_SEPARATOR, agent_session_base

    if not name or AGENT_SESSION_SEPARATOR not in name:
        return None
    return agent_session_base(name)


def bead_holder(issue: Issue) -> str | None:
    """Return who holds *issue*, or ``None`` when nobody does.

    An ``open`` bead is held too while it carries the record of an agent whose
    close could not be completed.
    """
    if issue.status in _HELD_STATUSES:
        return issue.assignee.strip() or None
    failure = issue.completion_failure
    if issue.status is Status.CLOSED or failure is None:
        return None
    return issue.assignee.strip() or failure.agent_name.strip() or None


def held_by_another_agent(issue: Issue, claimer: BeadClaimer) -> bool:
    """Return whether *issue* belongs to somebody other than *claimer*."""
    holder = bead_holder(issue)
    return holder is not None and not claimer.is_agent(holder)


def check_bead_takeover(
    project: str,
    issue: Issue,
    claimer: BeadClaimer,
    *,
    beads_dir: Path,
    own_launch_proc_id: str | None = None,
    now: float | None = None,
) -> BeadTakeoverCheck:
    """Return what the rule says about *claimer* and *issue* right now.

    *issue* comes from the store in *beads_dir*. This reads the earlier agent's
    artifacts and processes, so never call it on the TUI's event loop.
    """
    issue = with_unpublished_takeover(project, issue)
    moment = time.time() if now is None else now
    holder = bead_holder(issue)
    verdict = None
    machine = None
    remote = False
    if holder is not None and not claimer.is_agent(holder):
        verdict, remote = _read_verdict(
            project, issue, beads_dir, moment, own_launch_proc_id
        )
        machine = _foreign_machine(holder)
    own = holder is not None and claimer.is_agent(holder)
    decision = evaluate_bead_takeover(
        status=issue.status.value,
        assignee=issue.assignee.strip() or None,
        # Only the agent that failed to close the bead may just carry on.
        completion_failure=None if own else issue.completion_failure,
        verdict=verdict,
        claiming_agent=holder if own else claimer.agent_name,
        claiming_session=None if own else claimer.session,
        now=moment,
        settle_grace_seconds=SETTLE_GRACE_SECONDS,
        owner_remote=remote or machine is not None,
        owner_machine=machine,
    )
    return BeadTakeoverCheck(issue, decision, verdict, machine)


def _read_verdict(
    project: str,
    issue: Issue,
    beads_dir: Path,
    now: float,
    own_launch_proc_id: str | None,
) -> tuple[StrandedWorkVerdict | None, bool]:
    """Return the stranded-work verdict, and whether a member ran elsewhere."""
    _candidates, context, _rebuilt = read_stranded_snapshot(
        project, beads_dir, [issue.id]
    )
    # The report leaves a ``claimed`` bead out, because the waiting agent's claim
    # is cleaned up by its own job. The agent behind it is judged like any other.
    judged = (
        replace(issue, status=Status.IN_PROGRESS)
        if issue.status is Status.CLAIMED
        else issue
    )
    facts = payload_for_snapshot(
        project,
        now,
        [judged],
        [item for item in context if item.id != issue.id],
        own_launch_proc_id=own_launch_proc_id,
    )
    remote = any(
        member.get("remote")
        for bead in facts["beads"]
        if bead["id"] == issue.id
        for member in bead["members"]
    )
    verdicts = reduce_stranded_work(facts).verdicts
    return next((item for item in verdicts if item.bead_id == issue.id), None), remote


def _foreign_machine(holder: str) -> str | None:
    from sase.bead.changes.session import local_identity
    from sase.core.agent_identity_facade import foreign_agent_owner_root

    return foreign_agent_owner_root(holder, local_identity())


__all__ = [
    "BeadClaimer",
    "BeadTakeoverCheck",
    "bead_holder",
    "check_bead_takeover",
    "held_by_another_agent",
    "session_of",
]
