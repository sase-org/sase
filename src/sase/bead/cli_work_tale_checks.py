"""Decide whether the coder of a tale may start, without changing anything.

``sase bead work <tale>`` runs these checks for its preview, again after the
confirmation, and, for the task and its agents, right before the coder starts.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import shlex
from typing import TYPE_CHECKING

from sase.bead._cli_work_task_agents import TaskAgentLookup, TaskAgents
from sase.bead.cli_work_tale_evidence import TaleEvidence, tale_evidence
from sase.bead.cli_work_tale_lookup import TaleWorkError
from sase.bead.cli_work_task_slots import task_launch, task_work_slots
from sase.bead.model import Issue, IssueType, Status

if TYPE_CHECKING:
    from sase.macro.directive_edit import PromptWaitDirective
    from sase.main.plan_direct_approval import (
        DirectApprovalPlan,
        DirectApprovalRefusal,
    )
    from sase.plan_target import PlanTarget


@dataclass(frozen=True)
class TaleTask:
    """The task bead of a tale, as it is in its project's store right now."""

    plan: Path
    project: str
    issue: Issue
    beads_dir: Path
    close_event: str | None


@dataclass(frozen=True)
class TaleRunning:
    """Somebody already works on the task, so nothing is launched."""

    task: TaleTask
    agent_name: str
    state: str


@dataclass(frozen=True)
class TaleLaunch:
    """A launch that passed every check."""

    task: TaleTask
    evidence: TaleEvidence
    approval: DirectApprovalPlan
    fingerprint: tuple[object, ...]
    """All that a person confirms, to notice when some of it changes meanwhile."""

    @property
    def plan_label(self) -> str:
        """Name the plan the way a person can pass it back to this command."""
        return self.evidence.ref or str(self.evidence.source)


def _fingerprint(
    task: TaleTask, evidence: TaleEvidence, approval: DirectApprovalPlan
) -> tuple[object, ...]:
    issue = task.issue
    plans = {task.plan, evidence.source, evidence.archived}
    return (
        sorted(
            (str(path), path.read_bytes())
            for path in plans
            if path is not None and path.is_file()
        ),
        (issue.title, issue.description, issue.status, issue.assignee),
        (issue.size, issue.model, repr(issue.task_type_fields)),
        (evidence.approved, evidence.ref, evidence.source),
        repr(sorted(approval.decide_values.items())),
        approval.coder_prompt_preview,
    )


class TaleChecks:
    """The checks for one plan file. Asking again reads everything again."""

    def __init__(
        self,
        plan: Path,
        *,
        wait: PromptWaitDirective | None,
        urgency: int | None = None,
    ) -> None:
        self._plan = plan
        self._wait = wait
        self.urgency = urgency
        self._agents: TaskAgentLookup | None = None

    def check(self) -> TaleLaunch | TaleRunning:
        """Return the launch or who already runs, or raise for the first refusal."""
        task, agents = self._task_and_agents()
        if isinstance(agents, TaleRunning):
            return agents
        evidence = tale_evidence(self._plan, project=task.project, issue=task.issue)
        approval = self._approval(task, evidence, agents)
        if isinstance(approval, TaleRunning):
            return approval
        return TaleLaunch(
            task, evidence, approval, _fingerprint(task, evidence, approval)
        )

    def check_task(self) -> TaleTask | TaleRunning:
        """Check only the task and its agents, which others can change meanwhile."""
        task, agents = self._task_and_agents()
        return agents if isinstance(agents, TaleRunning) else task

    def _task_and_agents(self) -> tuple[TaleTask, TaskAgents | TaleRunning]:
        task = _require_task(self._plan)
        issue = task.issue
        if self._agents is None:
            self._agents = TaskAgentLookup(task_launch(issue.id, None))
        agents = self._agents.find(task_work_slots(issue.id, issue.assignee))
        if agents.blocked:
            reasons = "\n".join(target.detail for target in agents.blocked)
            raise TaleWorkError(f"nothing was launched for {issue.id}:\n{reasons}")
        if agents.running:
            [first, *_others] = agents.running
            state = first.current_state.lower()
            return task, TaleRunning(task, first.name, state)

        from sase.agent.bead_takeover import BeadTakeoverRefusedError, refuse_held_bead

        try:
            refuse_held_bead(task.project, issue.id)
        except BeadTakeoverRefusedError as exc:
            raise TaleWorkError(str(exc)) from exc
        return task, agents

    def _approval(
        self, task: TaleTask, evidence: TaleEvidence, agents: TaskAgents
    ) -> DirectApprovalPlan | TaleRunning:
        from sase._plan_approval_protocol import PlanApprovalActionError
        from sase.main.plan_direct_approval import (
            BeadWorkBinding,
            DirectApprovalRefusal,
            DirectApprovalRequest,
            resolve_direct_approval,
        )

        request = DirectApprovalRequest(
            selector=str(evidence.source),
            wait=self._wait,
            urgency=self.urgency,
            project=task.project,
            cwd=Path.cwd(),
            bead_work=BeadWorkBinding(
                bead_id=task.issue.id,
                source=evidence.source,
                approved=evidence.approved,
                plan_file=evidence.archived,
                recovery=evidence.recovery,
                receipt_is_foreign=evidence.receipt_is_foreign,
                earlier_agents=agents.ended,
                close_event=task.close_event,
            ),
        )
        try:
            approval = resolve_direct_approval(request)
        except PlanApprovalActionError as exc:
            raise TaleWorkError(str(exc)) from exc
        if isinstance(approval, DirectApprovalRefusal):
            return refused_or_running(task, approval)
        if approval is None or (evidence.approved and approval.recovery is None):
            raise TaleWorkError(
                f"the approval of {evidence.source} changed while it was read; try again"
            )
        if self._wait is not None and "%wait" not in approval.coder_prompt_preview:
            raise TaleWorkError("--wait could not be added to the coder's prompt")
        return approval


def refused_or_running(task: TaleTask, refusal: DirectApprovalRefusal) -> TaleRunning:
    """Return the running coder that *refusal* is about, or raise the refusal."""
    from sase.main.plan_direct_approval_recovery import prior_coder_word

    if refusal.code == "coder_running" and refusal.running is not None:
        return TaleRunning(
            task, refusal.running.name, prior_coder_word(refusal.running)
        )
    lines = [refusal.header.removeprefix("✗ "), *refusal.detail_lines]
    lines += [hint for hint in refusal.hints if not any(hint in line for line in lines)]
    raise TaleWorkError("\n".join(lines))


def _require_task(plan: Path) -> TaleTask:
    """Return the open task of *plan*, or raise for what stops a coder of it."""
    from sase.plan_target import resolve_plan_target

    target = resolve_plan_target(plan)
    approve = f"sase plan approve {shlex.quote(str(plan))}"
    waiting = target.awaiting_approval or _pending_proposal(plan)
    if waiting is not None:
        raise TaleWorkError(
            f"the plan {plan.stem} still waits for your approval. Approve it, which "
            f"also starts its coder: sase plan approve {waiting}"
        )
    bead_id = _named_bead(plan)
    if bead_id is None:
        raise TaleWorkError(
            f"the plan {plan.stem} names no task bead. To approve it and start its "
            f"coder: {approve}"
        )
    project = _require_project(target, bead_id)
    bead = target.bead
    if bead is None or bead.state == "unreadable":
        raise TaleWorkError(
            f"bead {bead_id} of the plan {plan.stem} cannot be read in {project}"
        )
    issue = bead.issue
    if bead.state == "missing" or issue is None:
        raise TaleWorkError(
            f"the plan {plan.stem} names bead {bead_id}, which {project} does not have"
        )
    if issue.issue_type is not IssueType.TASK:
        raise TaleWorkError(
            f"the plan {plan.stem} names {bead_id}, which is no task bead but of type "
            f"{issue.issue_type.value}. To approve it and start its coder: {approve}"
        )
    if issue.status is Status.CLOSED:
        from sase.agent.plan_coder_bind import how_it_closed

        raise TaleWorkError(
            f"bead {issue.id} of the plan {plan.stem} is closed.\n"
            f"{how_it_closed(issue)}\n"
            f"If there is more to do, open it and launch again: "
            f"sase bead open {issue.id}"
        )
    return _launchable(plan, project, issue)


def _launchable(plan: Path, project: str, issue: Issue) -> TaleTask:
    from sase.bead._cli_work_task_types import TaskBeadWorkError
    from sase.bead.cli_work_task_eligibility import require_launchable_task
    from sase.bead.standing import is_run_request
    from sase.bead.store_locator import canonical_beads_dir_for_project
    from sase.bead.task_launch import TaskLaunchBlocked

    if is_run_request(issue):
        raise TaleWorkError(
            f"{issue.id} is a requested run that waits for your approval. "
            f"To approve and start it: sase bead work {issue.id}"
        )
    beads_dir = canonical_beads_dir_for_project(project)
    if beads_dir is None:
        raise TaleWorkError(f"the bead store of {project} cannot be read")
    try:
        close_events = require_launchable_task(issue, beads_dir)
    except TaskLaunchBlocked as exc:
        raise TaleWorkError(str(exc), exit_code=2) from exc
    except TaskBeadWorkError as exc:
        raise TaleWorkError(str(exc)) from exc
    return TaleTask(plan, project, issue, beads_dir, close_events.get(issue.id))


def _require_project(target: PlanTarget, bead_id: str) -> str:
    """Return the project of the plan and its bead, which must be the same one."""
    from sase.plan_target import enabled_project
    from sase.sdd.plan_project import read_plan_project_file

    named = read_plan_project_file(target.path)
    if named is not None and enabled_project(named) != target.project:
        raise TaleWorkError(
            f"the plan {target.path.stem} says that it belongs to {named}, which is no "
            f"enabled project, but its bead {bead_id} belongs to "
            f"{target.project or 'no known project'}"
        )
    if target.project is None:
        raise TaleWorkError(
            f"cannot tell which project the plan {target.path.stem} and its bead "
            f"{bead_id} belong to. See `sase project list`"
        )
    return target.project


def _named_bead(plan: Path) -> str | None:
    from sase.sdd.frontmatter import parse_frontmatter

    try:
        fields, _body, _had = parse_frontmatter(plan.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 - the plan cannot be used either way.
        raise TaleWorkError(f"the plan {plan} cannot be read: {exc}") from exc
    bead = fields.get("bead")
    return bead.strip() or None if isinstance(bead, str) else None


def _pending_proposal(plan: Path) -> str | None:
    """Return the waiting proposal of *plan*, even behind another plan's receipt."""
    from sase.main.plan_pending import PendingPlanMatch, resolve_pending_plan_selector

    found = resolve_pending_plan_selector(str(plan))
    if isinstance(found, PendingPlanMatch) and found.plan.matched_by == "path":
        return found.plan.name
    return None


__all__ = [
    "TaleChecks",
    "TaleLaunch",
    "TaleRunning",
    "TaleTask",
    "refused_or_running",
]
