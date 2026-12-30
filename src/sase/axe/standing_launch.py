"""Record a standing task's run, then launch the agents that work on it.

A run bead is recorded, published and held before the first agent starts, and
every agent of the launch records it as its launch bead. A small file keeps the
launch until it is clear whether an agent started. So after a crash the next
tick finds the same run by its job run ID and finishes the same launch, and a
launch that starts nobody ends its run.

Once a launch has its batch, batch recovery owns what is left to start. Once it
has an agent, :mod:`sase.axe.standing_settle` owns the run.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from sase.agent.launch_bead import launch_bead_env
from sase.bead.model import Issue, Status
from sase.standing_review import StandingReviewError, review_plugins

from . import state
from .chop_policy import ChopPreflight
from .chop_proposal_models import PlannedChopProposal, PreparedChopProposal
from .chop_proposals import plan_chop_proposals, proposal_previews
from .chop_runner_script_lifecycle import finalize_script_chop_run
from .chop_runner_script_result_keys import release_unlaunched_once_per_keys
from .chop_runner_script_result_launch import launch_accepted_script_chop_proposals
from .chop_runner_trace import NO_PYTHON_TRACEBACK
from .chop_runner_types import ChopRunOutcome, RunStart
from .config import ChopConfig
from .standing_check import evidence_of, findings_of, proposed_items, title_of
from .standing_open_run import OpenRun, adopt_open_runs, job_run_ref
from .standing_reviewed import ask_for_review, reviewed_runs, unjudged_bead
from .standing_store import (
    StandingRefusal,
    StandingStore,
    StandingStoreError,
    decide_start,
    find_standing_task,
    leased_standing_store,
    only_start,
    publish_store,
    recent_runs,
    standing_project,
)

_Progress = Literal["unknown", "pending", "started", "none"]


@dataclass(frozen=True)
class _StandingLaunch:
    """One launch, as the file that survives a crash describes it."""

    routine: str
    job: str
    run_id: str
    started_at: str
    result_file: str
    project: str
    key: str
    request: dict[str, Any]
    """What the core gets to record the run."""

    plans: tuple[PlannedChopProposal, ...]
    preflight: ChopPreflight
    findings: list[dict[str, Any]]
    """What the run works on."""

    beads_dir: str = ""
    """The leased store that may hold the run before it is published."""

    ended: str = ""
    """Why the launch is over although no agent started."""

    @property
    def external_ref(self) -> str:
        return str(self.request["external_ref"])

    @property
    def label(self) -> str:
        return f"{self.routine}/{self.job}"

    @property
    def path(self) -> Path:
        return _launch_path(self.routine, self.job)

    def save(self) -> None:
        state.atomic_write_json(self.path, asdict(self))

    def forget(self) -> None:
        self.path.unlink(missing_ok=True)

    def hand_over(self) -> None:
        """Leave the run, which has an agent now, to whoever settles it."""
        OpenRun(
            routine=self.routine,
            job=self.job,
            run_id=self.run_id,
            started_at=self.started_at,
            project=self.project,
            key=self.key,
            findings=self.findings,
        ).save()
        self.forget()

    def say(self, message: str) -> None:
        state.append_chop_run_output(
            self.routine, self.job, self.run_id, f"Standing task: {message}\n"
        )


@dataclass(frozen=True)
class _Work:
    """What one run may work on now."""

    task: Issue
    runs: list[Issue]
    accepted: list[PreparedChopProposal]
    findings: list[dict[str, Any]]


@dataclass(frozen=True)
class AgentLaunchers:
    """How the runner starts agents, and when it must stop doing so."""

    one: Callable[..., Any] | None
    many: Callable[..., Any] | None
    pause_requested: Callable[[], bool] | None
    chop_verbose: bool = False


def launch_standing_run(
    *,
    lumberjack_name: str,
    chop: ChopConfig,
    run_id: str,
    started_at: datetime,
    result_path: Path,
    preflight: ChopPreflight,
    structured_result: dict[str, Any],
    accepted_proposals: Sequence[PreparedChopProposal],
    launchers: AgentLaunchers,
    start: RunStart | None = None,
) -> ChopRunOutcome:
    """Launch *accepted_proposals* as one run, if the standing task allows it.

    Otherwise launches nothing, and the job run says why. It launches nothing
    either when a person reviews each run: then a plugin makes a task for it.
    *start* is given when somebody asked for the run.
    """
    assert chop.standing is not None
    accepted = list(accepted_proposals)

    def nothing(
        reason: str, *, again: bool = False, failed: bool = False
    ) -> ChopRunOutcome:
        return _launch_nothing(
            lumberjack_name,
            chop.name,
            run_id,
            started_at,
            reason,
            structured_result=structured_result,
            proposals=accepted,
            preflight=preflight,
            again=again,
            failed=failed,
            chop_verbose=launchers.chop_verbose,
        )

    try:
        plugins = review_plugins() if chop.runs.review == "each" else None
        project = standing_project(chop.target)
        with only_start(project, chop.standing) as is_only:
            if not is_only:
                return nothing(_BUSY, again=True)
            holder = f"standing:{lumberjack_name}/{chop.name}"
            with leased_standing_store(project, holder=holder) as store:
                work = _find_work(
                    store,
                    lumberjack_name=lumberjack_name,
                    chop=chop,
                    project=project,
                    structured_result=structured_result,
                    accepted=accepted,
                    start=start,
                )
                if isinstance(work, str):
                    return nothing(work)
                if plugins is None:
                    found = _prepare(
                        store,
                        work,
                        lumberjack_name=lumberjack_name,
                        chop=chop,
                        project=project,
                        run_id=run_id,
                        started_at=started_at,
                        result_path=result_path,
                        preflight=preflight,
                        start=start,
                    )
                    if isinstance(found, str):
                        return nothing(found)
                    launch = found
                    kept = {plan.proposal.index for plan in launch.plans}
                    set_aside = [item for item in accepted if item.index not in kept]
                    if set_aside:
                        _release_keys(launch, set_aside, after="its item was set aside")
                    recorded = _record(store, launch)
            if plugins is None:
                return _run_launch(launch, recorded, chop, structured_result, launchers)
            for earlier in reviewed_runs(lumberjack_name, chop.name):
                if unjudged := unjudged_bead(earlier, work.task, work.runs):
                    return nothing(f"{work.task.id}: {unjudged.id} has no verdict yet")
            asked = OpenRun(
                routine=lumberjack_name,
                job=chop.name,
                run_id=run_id,
                started_at=datetime.now(UTC).isoformat(),
                project=project,
                key=chop.standing,
                findings=work.findings,
                review=True,
            )
            answer, review_task = ask_for_review(
                plugins,
                asked,
                work.task,
                title=title_of(work.findings),
                evidence=evidence_of(work.findings),
                proposals=work.accepted,
            )
            outcome = nothing(answer)
            outcome.review_task = review_task
            return outcome
    except StandingReviewError as exc:
        return nothing(str(exc), failed=True)
    except (StandingRefusal, StandingStoreError) as exc:
        return nothing(f"cannot tell whether a run may start: {exc}", again=True)


def continue_standing_launch(
    lumberjack_name: str, chop: ChopConfig, launchers: AgentLaunchers
) -> ChopRunOutcome | None:
    """Finish the launch that an earlier call of this job left behind.

    Returns ``None`` when nothing is left of it and the job may run as usual.
    Call it after batch recovery, which starts what a batch still has to start.
    """
    launch = _read_launch(lumberjack_name, chop.name)
    if launch is None:
        return None

    def waiting(reason: str) -> ChopRunOutcome:
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="skipped",
            run_id=launch.run_id if launch else None,
            reason=reason,
            advances_cadence=False,
            skip_reason="inhibited",
            chop_verbose=launchers.chop_verbose,
        )

    with only_start(launch.project, launch.key) as is_only:
        if not is_only:
            return waiting(_BUSY)
        launch = _read_launch(lumberjack_name, chop.name)
        if launch is None:
            return None
        progress = _progress(launch)
        if progress == "unknown":
            return waiting("the launch of its last run cannot be read")
        if progress == "pending":
            return waiting("its last run still has agents to start")
        try:
            if progress == "started":
                launch.hand_over()
                return None
            if launch.ended or _has_batch(launch):
                _settle(launch, launch.ended or "its launch ended")
                return None
            _publish_leftover(launch)
            holder = f"standing:{launch.label}"
            with leased_standing_store(launch.project, holder=holder) as store:
                recorded = _record(store, launch)
            launch.say("no agent of this run has started yet, launching them now")
            # The reason of an earlier try must not stay on a run that launches.
            state.finish_chop_run(
                launch.routine,
                launch.job,
                launch.run_id,
                status="running",
                finished_at=None,
                duration_ms=0,
                reason="",
            )
            result = state.read_json(Path(launch.result_file)) or {}
            return _run_launch(launch, recorded, chop, result, launchers)
        except (StandingRefusal, StandingStoreError) as exc:
            return waiting(str(exc))


_BUSY = "another start for this standing task is under way"


def _find_work(
    store: StandingStore,
    *,
    lumberjack_name: str,
    chop: ChopConfig,
    project: str,
    structured_result: Mapping[str, Any],
    accepted: Sequence[PreparedChopProposal],
    start: RunStart | None,
) -> _Work | str:
    """Return what a run may work on now, or why none may start."""
    label = f"{lumberjack_name}/{chop.name}"
    assert chop.standing is not None
    task = find_standing_task(store.beads_dir, chop.standing)
    if task is None:
        return (
            f"no standing task {chop.standing!r} in {project}. "
            f"Create it with sase standing new {label} -P {project}"
        )
    store.repair_hold(task)
    adopt_open_runs(
        lumberjack_name,
        chop.name,
        project=project,
        key=chop.standing,
        runs=store.open_runs(task),
    )
    findings = findings_of(structured_result, project=project, proposed=len(accepted))
    runs = recent_runs(store.beads_dir, task, chop.runs)
    decision = decide_start(
        task,
        runs,
        project=project,
        policy=chop.runs,
        findings=findings,
        proposed_items=proposed_items(
            structured_result, [item.item for item in accepted]
        ),
        manual=start is not None,
    )
    if not decision["may_start"]:
        return f"{task.id}: {decision['reason']}"
    items = list(decision["items"])
    if isinstance(structured_result.get("findings"), list):
        accepted = _keep_items(accepted, frozenset(items))
    if not accepted:
        return f"{task.id}: no launch was proposed for {', '.join(items)}"
    worked_on = [finding for finding in findings if finding["item"] in items]
    return _Work(task, runs, list(accepted), worked_on)


def _prepare(
    store: StandingStore,
    work: _Work,
    *,
    lumberjack_name: str,
    chop: ChopConfig,
    project: str,
    run_id: str,
    started_at: datetime,
    result_path: Path,
    preflight: ChopPreflight,
    start: RunStart | None,
) -> _StandingLaunch | str:
    """Return the launch for *work*, on file, or why there is none."""
    assert chop.standing is not None
    task = work.task
    try:
        plans = plan_chop_proposals(work.accepted)
    except Exception as exc:  # noqa: BLE001 - planning failures end this launch.
        return f"{task.id}: the launch could not be planned: {exc}"
    launch = _StandingLaunch(
        routine=lumberjack_name,
        job=chop.name,
        run_id=run_id,
        started_at=started_at.isoformat(),
        result_file=str(result_path),
        project=project,
        key=chop.standing,
        request={
            "standing_id": task.id,
            "external_ref": f"{job_run_ref(lumberjack_name, chop.name)}{run_id}",
            "title": title_of(work.findings),
            "size": "small",
            "item": "\n".join(str(finding["item"]) for finding in work.findings),
            "evidence": evidence_of(work.findings),
            "creation_reason": (
                start.why
                if start
                else f"{lumberjack_name}/{chop.name} found that {task.id} is not true"
            ),
            "request_id": (start.request_id if start else "") or None,
        },
        plans=tuple(plans),
        preflight=preflight,
        findings=work.findings,
        beads_dir=str(store.beads_dir),
    )
    launch.save()
    return launch


def _record(store: StandingStore, launch: _StandingLaunch) -> Issue | str:
    """Return the run to launch for, or why the launch is over."""
    try:
        run = store.record_run(launch.request)
    except StandingRefusal as exc:
        reason = str(exc)
        replace(launch, ended=reason).save()
        store.settle_unstarted(launch.external_ref, job=launch.label, reason=reason)
        return reason
    if run.status is Status.CLOSED:
        return f"run {run.id} was closed before any agent started"
    return run


def _run_launch(
    launch: _StandingLaunch,
    recorded: Issue | str,
    chop: ChopConfig,
    structured_result: dict[str, Any],
    launchers: AgentLaunchers,
) -> ChopRunOutcome:
    """Launch the agents of the recorded run and settle it if none started."""
    started_at = datetime.fromisoformat(launch.started_at)
    proposals = [plan.proposal for plan in launch.plans]
    if isinstance(recorded, str):
        outcome = _launch_nothing(
            launch.routine,
            launch.job,
            launch.run_id,
            started_at,
            recorded,
            structured_result=structured_result,
            proposals=proposals,
            preflight=launch.preflight,
            chop_verbose=launchers.chop_verbose,
        )
        launch.forget()
        return outcome
    launch.say(f"recorded run {recorded.id} for {launch.request['standing_id']}")
    run_env = launch_bead_env(recorded.id)
    plans = [
        replace(
            plan, proposal=replace(plan.proposal, env={**plan.proposal.env, **run_env})
        )
        for plan in launch.plans
    ]
    accepted = [plan.proposal for plan in plans]
    outcome = launch_accepted_script_chop_proposals(
        lumberjack_name=launch.routine,
        chop=chop,
        run_id=launch.run_id,
        started_at=started_at,
        result_path=Path(launch.result_file),
        chop_verbose=launchers.chop_verbose,
        preflight=launch.preflight,
        structured_result=structured_result,
        prepared_proposals=accepted,
        accepted_proposals=accepted,
        proposals=proposal_previews(accepted, launch_plans=plans),
        once_per_decisions={},
        once_per_effective_waits={},
        launch_plans=plans,
        launch_agent_from_cwd_fn=launchers.one,
        launch_agents_from_cwd_fn=launchers.many,
        pause_requested_fn=launchers.pause_requested,
    )
    outcome.run_bead_id = recorded.id
    progress = _progress(launch)
    if progress == "started":
        launch.hand_over()
    elif progress == "none":
        reason = str(outcome.error or outcome.reason or "its launch ended")
        replace(launch, ended=reason).save()
        try:
            _settle(launch, reason)
        except StandingStoreError as exc:
            launch.say(f"{recorded.id} is still open, the next tick closes it: {exc}")
    return outcome


def _settle(launch: _StandingLaunch, reason: str) -> None:
    holder = f"standing:{launch.label}"
    with leased_standing_store(launch.project, holder=holder) as store:
        try:
            store.settle_unstarted(launch.external_ref, job=launch.label, reason=reason)
        except StandingRefusal as exc:
            raise StandingStoreError(str(exc)) from exc
    launch.forget()


def _launch_nothing(
    routine: str,
    job: str,
    run_id: str,
    started_at: datetime,
    reason: str,
    *,
    structured_result: dict[str, Any],
    proposals: Sequence[PreparedChopProposal],
    preflight: ChopPreflight,
    again: bool = False,
    failed: bool = False,
    chop_verbose: bool,
) -> ChopRunOutcome:
    """Record *reason* as the result of the job run, or as its error if *failed*.

    With *again* the next tick tries again instead of waiting for the cadence.
    A launch that is still on file keeps its keys and its checkpoint.
    """
    unfinished = again and _is_on_file(routine, job, run_id)
    state.append_chop_run_output(routine, job, run_id, f"Standing task: {reason}\n")
    if not unfinished:
        release_unlaunched_once_per_keys(
            lumberjack_name=routine,
            chop_name=job,
            run_id=run_id,
            accepted_proposals=list(proposals),
            successful_launches=[],
            after="no run started",
        )
    previews = proposal_previews(list(proposals), launch_plans=[])
    status: Literal["action_failed", "skipped"] = (
        "action_failed" if failed else "skipped"
    )
    error = RuntimeError(reason) if failed else None
    traceback = NO_PYTHON_TRACEBACK if failed else None
    finalize_script_chop_run(
        lumberjack_name=routine,
        chop_name=job,
        run_id=run_id,
        started_at=started_at,
        status=status,
        exit_code=0,
        error=error,
        tb=traceback,
        result_file=f"{run_id}.result.json",
        structured_result=structured_result,
        proposals=previews,
        launches=[],
        dry_run=False,
        reason=reason,
        preflight=None if unfinished else preflight,
        # The statement is still false, so an on-success cursor must not move.
        checkpoint_event="action_failed",
    )
    return ChopRunOutcome(
        lumberjack_name=routine,
        chop_name=job,
        status=status,
        run_id=run_id,
        exit_code=0,
        error=error,
        traceback=traceback,
        result=structured_result,
        proposals=tuple(previews),
        reason=reason,
        advances_cadence=not again,
        skip_reason=None if failed else "inhibited",
        chop_verbose=chop_verbose,
    )


def _release_keys(
    launch: _StandingLaunch, proposals: list[PreparedChopProposal], *, after: str
) -> None:
    release_unlaunched_once_per_keys(
        lumberjack_name=launch.routine,
        chop_name=launch.job,
        run_id=launch.run_id,
        accepted_proposals=proposals,
        successful_launches=[],
        after=after,
    )


def _keep_items(
    proposals: Sequence[PreparedChopProposal], items: frozenset[str]
) -> list[PreparedChopProposal]:
    """Drop the proposals for other items, and the waits for what is dropped."""
    kept: list[PreparedChopProposal] = []
    dropped: dict[int | str | None, int | str | None] = {}
    for proposal in proposals:
        wait_on = dropped.get(proposal.wait_on, proposal.wait_on)
        if proposal.item is None or proposal.item in items:
            kept.append(replace(proposal, wait_on=wait_on))
            continue
        dropped[proposal.index] = wait_on
        if proposal.proposal_id is not None:
            dropped[proposal.proposal_id] = wait_on
    return kept


# --- The file of an unfinished launch --------------------------------------------


def _launch_path(routine: str, job: str) -> Path:
    return state.chop_runs_dir(routine, job).parent / "standing_launch.json"


def _read_launch(routine: str, job: str) -> _StandingLaunch | None:
    raw = state.read_json(_launch_path(routine, job))
    if not isinstance(raw, dict):
        return None
    try:
        plans = tuple(
            PlannedChopProposal(
                **{**plan, "proposal": PreparedChopProposal(**plan["proposal"])}
            )
            for plan in raw["plans"]
        )
        preflight = ChopPreflight(**raw["preflight"])
        return _StandingLaunch(**{**raw, "plans": plans, "preflight": preflight})
    except (KeyError, TypeError):
        return None


def _is_on_file(routine: str, job: str, run_id: str) -> bool:
    launch = _read_launch(routine, job)
    return launch is not None and launch.run_id == run_id


def _publish_leftover(launch: _StandingLaunch) -> None:
    """Publish a run that was recorded in a lease that ended before the push.

    Another lease can get another clone. Without this it would not know the run
    and would record a second one.
    """
    beads_dir = Path(launch.beads_dir)
    if launch.beads_dir and beads_dir.is_dir():
        publish_store(beads_dir)


def _has_batch(launch: _StandingLaunch) -> bool:
    return _progress_of_batch(launch) is not None


def _progress(launch: _StandingLaunch) -> _Progress:
    """Return how far the launch got, as its batch says."""
    return _progress_of_batch(launch) or "none"


def _progress_of_batch(launch: _StandingLaunch) -> _Progress | None:
    from ._chop_batch_recovery_shared import batch_needs_resume
    from .chop_batch_store import (
        ChopBatchError,
        ChopBatchNotFoundError,
        batch_has_unsettled_cancelled_dispatch,
        load_chop_batch,
    )

    try:
        batch = load_chop_batch(launch.routine, launch.job, launch.run_id)
    except ChopBatchNotFoundError:
        return None
    except ChopBatchError:
        return "unknown"
    if any(member["status"] == "launched" for member in batch["members"]):
        return "started"
    if batch_needs_resume(batch) or batch_has_unsettled_cancelled_dispatch(batch):
        return "pending"
    return "none"


__all__ = ["AgentLaunchers", "continue_standing_launch", "launch_standing_run"]
