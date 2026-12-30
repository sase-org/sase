"""Check a standing task, or start a run on it, because somebody asked.

A person's start runs now. It skips the schedule, the trigger's threshold and the
daily limit, and goes through the same launch as a scheduled run. An agent's start
only records a request, which waits until a person approves it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sase.bead.cross_project import enabled_project_store_snapshots
from sase.bead.model import Issue
from sase.bead.standing import is_run_request, pause_hold, start_hold
from sase.core.bead_read_facade import list_issue_page, show

from . import standing_inventory, state
from .chop_runner_types import ChopMatch, ChopRunOutcome, RunStart, find_configured_chop
from .config import AxeConfig, ChopConfig
from .standing_check import (
    StandingCheck,
    evidence_of,
    run_standing_check,
    title_of,
    without_threshold,
)
from .standing_inventory import StandingJob
from .standing_open_run import job_run_ref
from .standing_store import (
    StandingRefusal,
    StandingStore,
    StandingStoreError,
    find_standing_task,
    leased_standing_store,
    only_start,
    standing_project,
)

type StartState = Literal["launched", "in_review", "already_true", "held", "failed"]


@dataclass(frozen=True)
class StandingTarget:
    """One configured job, and the standing task that it checks."""

    job: StandingJob
    match: ChopMatch
    axe_config: AxeConfig
    task: Issue | None

    @property
    def chop(self) -> ChopConfig:
        return self.match.chop

    @property
    def beads_dir(self) -> Path:
        beads_dir = self.job.store.origin.beads_dir
        if beads_dir is None:
            raise ValueError(f"{self.job.store.origin.project_label} has no bead store")
        return beads_dir

    def the_task(self) -> Issue:
        if self.task is None:
            raise ValueError(
                f"{self.job.label} has no standing task yet. Ask a person to run "
                f"sase standing new {self.job.label} "
                f"-P {self.job.store.origin.project_label}"
            )
        return self.task


@dataclass(frozen=True)
class _StartResult:
    """What became of a start."""

    state: StartState
    message: str
    """Why nothing was launched, or the task in which a person reviews the run."""

    run_id: str = ""
    agents: tuple[str, ...] = ()


def find_target(name: str, project: str | None = None) -> StandingTarget:
    """Return the job that a standing task's ID, or a job name, stands for."""
    jobs = standing_inventory.matching_jobs(
        standing_inventory.configured_jobs(enabled_project_store_snapshots()),
        None,
        project,
    )
    named = standing_inventory.matching_jobs(jobs, name, None)
    found = [(job, _task_of(job)) for job in named or jobs]
    if not named:
        found = [(job, task) for job, task in found if task and task.id == name]
    if not found:
        raise ValueError(
            f"No job on this machine checks {name}. See sase standing list."
        )
    if len(found) > 1:
        choices = ", ".join(
            f"{job.label} -P {job.store.origin.project_label}" for job, _task in found
        )
        raise ValueError(f"{name} stands for several jobs. Choose one: {choices}")
    [(job, task)] = found
    config = standing_inventory.load_axe_config()
    match = find_configured_chop(config, job.instance, job.routine)
    return StandingTarget(job, match, config, task)


def _task_of(job: StandingJob) -> Issue | None:
    beads_dir = job.store.origin.beads_dir
    if beads_dir is None or job.store.unavailable_reason:
        return None
    return find_standing_task(beads_dir, job.key)


def check_now(target: StandingTarget, *, any_change: bool = False) -> StandingCheck:
    """Run the check of the job. *any_change* ignores the trigger's threshold."""
    from .chop_runner_context import build_oneshot_context

    chop = without_threshold(target.chop) if any_change else target.chop
    routine = target.match.lumberjack_name
    return run_standing_check(
        routine,
        chop,
        target.axe_config,
        project=standing_project(chop.target),
        context_file=build_oneshot_context(routine, target.axe_config),
        timeout=chop.timeout or target.match.lumberjack.chop_timeout,
    )


# --- A person's start ---------------------------------------------------------------


def start_now(target: StandingTarget, start: RunStart) -> _StartResult:
    """Check the statement, and launch a run if it is false."""
    held = _observing(target) or start_hold(target.beads_dir, target.the_task())
    if held:
        return _StartResult("held", held)
    checked = check_now(target, any_change=True)
    if checked.findings is None:
        return _StartResult("held", f"the check cannot tell: {checked.reason}")
    if not checked.findings:
        if start.request_id:
            return _close_request(target, start.request_id, checked)
        return _StartResult("already_true", checked.reason)

    from .chop_runner import run_configured_chop_once

    outcome = run_configured_chop_once(
        lumberjack_name=target.match.lumberjack_name,
        chop=without_threshold(target.chop),
        axe_config=target.axe_config,
        chop_timeout_default=target.match.lumberjack.chop_timeout,
        wait_runners_default=target.match.lumberjack.wait_runners,
        source="manual",
        started_by="sase standing start",
        start=start,
    )
    if outcome.review_task:
        return _in_review(target, start, outcome.review_task)
    return _result_of(outcome, start)


def start_request(request: Issue) -> _StartResult:
    """Start the run that *request* asked for, which a person has approved."""
    if not is_run_request(request) or request.works_on is None:
        raise ValueError(f"{request.id} does not wait for an approval")
    target = find_target(request.works_on.bead_id)
    return start_now(target, RunStart(request.creation_reason, request.id))


def _observing(target: StandingTarget) -> str | None:
    if not target.chop.runs.observe:
        return None
    return f"{target.job.label} only observes (runs.observe is true), so it records no runs"


def _result_of(outcome: ChopRunOutcome, start: RunStart) -> _StartResult:
    run_id = outcome.run_bead_id or ""
    if start.request_id and run_id and run_id != start.request_id:
        # The job had an unfinished launch, and finishing that one came first.
        return _StartResult("held", f"{run_id} started first")
    agents = tuple(str(launch["agent_name"]) for launch in outcome.launches)
    if outcome.status in ("launched", "action_succeeded") or (run_id and agents):
        return _StartResult("launched", str(outcome.error or ""), run_id, agents)
    if outcome.status == "already_running":
        return _StartResult("held", "the job runs right now. Try again when it is done")
    why = str(outcome.error or outcome.reason or f"the job ended as {outcome.status}")
    return _StartResult("failed" if run_id else "held", why, run_id)


def _close_request(
    target: StandingTarget, request_id: str, checked: StandingCheck
) -> _StartResult:
    """Close a request that has nothing left to do."""
    label = f"{target.match.lumberjack_name}/{target.chop.name}"
    held = _end_request(
        target,
        request_id,
        lambda store, run: store.settle(
            run,
            {
                "verdict": "already_true",
                "summary": "Nothing was left to do when it was approved",
                "verify": f"Run sase standing check {target.the_task().id}.",
                "no_evidence": checked.reason or "The check found nothing.",
                "recorded_by": label,
            },
        ),
    )
    if held:
        return _StartResult("held", held)
    return _StartResult("already_true", checked.reason, request_id)


def _in_review(target: StandingTarget, start: RunStart, task: str) -> _StartResult:
    """Return that a person reviews the run in *task*, whose bead is the run.

    So the request never becomes one. It is canceled, or it would ask again.
    """
    if start.request_id:
        reason = f"The run was started for your review instead: {task}"
        held = _end_request(
            target,
            start.request_id,
            lambda store, run: store.cancel_request(run, reason),
        )
        if held:
            return _StartResult(
                "held", f"{task} was made for it, but the request stays open: {held}"
            )
    return _StartResult("in_review", task)


def _end_request(
    target: StandingTarget,
    request_id: str,
    end: Callable[[StandingStore, Issue], object],
) -> str | None:
    """Apply *end* to a request that still waits, or return why it could not."""
    project = standing_project(target.chop.target)
    holder = f"standing:{target.match.lumberjack_name}/{target.chop.name}"
    try:
        with only_start(project, target.job.key) as is_only:
            if not is_only:
                return "another start is under way"
            with leased_standing_store(project, holder=holder) as store:
                run = show(store.beads_dir, request_id)
                if not is_run_request(run):
                    return f"{run.id} was decided already"
                end(store, run)
    except (StandingRefusal, StandingStoreError) as exc:
        return str(exc)
    return None


# --- An agent's start ---------------------------------------------------------------


def prepare_request(
    target: StandingTarget, *, why: str, created_by: str | None
) -> dict[str, Any] | str:
    """Return the request for a run, or why there is nothing to ask for.

    An open run is no reason to refuse, since the request can wait for its end.
    """
    task = target.the_task()
    if held := _observing(target) or pause_hold(task):
        raise ValueError(held)
    if earlier := _request_of(target.beads_dir, task, created_by):
        raise ValueError(f"You already requested {earlier} on {task.id}")
    checked = check_now(target, any_change=True)
    if checked.findings is not None and not checked.findings:
        return checked.reason or "the check found nothing"
    findings = checked.findings or []
    routine, job = target.match.lumberjack_name, target.chop.name
    return {
        "standing_id": task.id,
        "external_ref": (
            f"{job_run_ref(routine, job)}request-{state.generate_chop_run_id()}"
        ),
        "title": title_of(findings) if findings else task.title,
        "size": "small",
        "item": "\n".join(str(finding["item"]) for finding in findings),
        "evidence": (
            evidence_of(findings)
            if findings
            else f"The check could not tell: {checked.reason}"
        ),
        "creation_reason": why,
        "created_by": created_by,
    }


def _request_of(beads_dir: Path, task: Issue, created_by: str | None) -> str | None:
    """Return the open request on *task* from the same agent, in any of its turns.

    The core refuses a second one from the same turn, also when two race.
    """
    from sase.bead.model import Status
    from sase.bead.runs import is_run_on
    from sase.plan_chain import AGENT_SESSION_SEPARATOR

    if not created_by:
        return None
    agent = created_by.partition(AGENT_SESSION_SEPARATOR)[0]
    _, waiting = list_issue_page(beads_dir, statuses=[Status.READY], task_types=["run"])
    return next(
        (
            run.id
            for run in waiting
            if is_run_on(run, task.id)
            and run.created_by.partition(AGENT_SESSION_SEPARATOR)[0] == agent
        ),
        None,
    )


__all__ = [
    "StandingTarget",
    "check_now",
    "find_target",
    "prepare_request",
    "start_now",
    "start_request",
]
