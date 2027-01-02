"""Check again once a run's agents have ended, and settle the run.

Every tick looks at the open runs of a job. As long as an agent works, or may
come back after a restart, nothing happens. Then the job's check runs again. It
is judged only if it reads a checkout that has everything the run landed. The
core gives the verdict, and one write to the bead store settles the run. What
cannot be told now is tried again on the next tick.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.bead.model import Issue, Status
from sase.bead_time_presentation import bead_age_label

from . import state
from .config import AxeConfig, ChopConfig
from .standing_agents import (
    RunAgents,
    RunEnd,
    end_of_all,
    look_at_agents,
    queued_launches,
    saved_end,
)
from .standing_check import StandingCheck, run_standing_check
from .standing_endings import unsaved_endings
from .standing_notices import (
    tell_paused,
    tell_queued,
    tell_set_aside,
    tell_unjudged,
    tell_unsettled,
)
from .standing_open_run import OpenRun, open_run, open_runs
from .standing_reviewed import (
    closed_at,
    decided,
    save_verdict,
    unjudged_bead,
    verdict_fields,
    verdict_key,
)
from .standing_store import (
    HISTORY_RUNS,
    StandingRefusal,
    StandingStoreError,
    decide_verdict,
    find_standing_task,
    leased_standing_store,
    only_start,
    recent_runs,
)

if TYPE_CHECKING:
    from sase.agent.bead_stop.report import LandedCommit

_logger = logging.getLogger(__name__)

#: How long a run may wait for its first agent, or for its verdict, before a
#: person hears about it.
_NOTICE_AFTER = timedelta(hours=6)
#: The same for a check that works but is undecided. What it waits for, such as a
#: nightly job, often comes once a day.
_UNDECIDED_NOTICE_AFTER = timedelta(days=2)
_PAUSE_REASON = "3 misses in a row"
#: The most commits that a return lists.
_MAX_EVIDENCE = 20


@dataclass(frozen=True)
class _OpenQuestion:
    """Why a run has no verdict yet."""

    reason: str
    undecided: bool = False

    @property
    def notice_after(self) -> timedelta:
        return _UNDECIDED_NOTICE_AFTER if self.undecided else _NOTICE_AFTER


def tend_open_runs(
    lumberjack_name: str,
    chop: ChopConfig,
    axe_config: AxeConfig,
    *,
    context_file: str,
    timeout: int | None,
    due: bool = False,
) -> None:
    """Settle the runs of *chop* whose agents have ended, as far as possible.

    Also saves how each agent ended, while others of the run may still work.
    A run that a person reviews gets its verdict only when the job is *due*.
    """
    check = partial(
        run_standing_check,
        lumberjack_name,
        chop,
        axe_config,
        context_file=context_file,
        timeout=timeout,
    )
    for listed in open_runs(lumberjack_name, chop.name):
        with only_start(listed.project, listed.key) as is_only:
            run = open_run(lumberjack_name, chop.name, listed.run_id)
            if not is_only or run is None:
                continue
            if run.review:
                _save_endings(run)
                if due:
                    _tend_review(run, chop, check)
                continue
            if _is_active(run):
                _save_endings(run)
                if not run.observe:
                    _watch_queue(run)
                continue
            agents = look_at_agents(run.project, run.run_id, run.started_at)
            if agents.working:
                _save_endings(run)
                continue
            if not run.ended_at:
                run = replace(run, ended_at=_now().isoformat())
                run.save()
            try:
                open_question = (
                    _OpenQuestion(agents.gap)
                    if agents.gap
                    else _settle(run, chop, agents, check)
                )
            except (StandingRefusal, StandingStoreError) as exc:
                open_question = _OpenQuestion(str(exc))
            if open_question:
                _save_endings(run)
                _report_silence(run, open_question)


def _save_endings(run: OpenRun) -> None:
    """Save how the agents of *run* ended, as far as its beads don't say it yet.

    A reviewed run has a bead for each time that its work was sent back. What
    fails here is tried again on the next tick and must not keep a verdict back.
    """
    if run.observe:
        return
    since = datetime.fromisoformat(run.started_at).replace(microsecond=0)
    try:
        _, history = _published(run)
        beads = (
            [
                bead
                for bead in history
                if bead.task_type != "run"
                and datetime.fromisoformat(bead.created_at) >= since
            ]
            if run.review
            else [bead for bead in [_bead_of(run, history)] if bead is not None]
        )
        for bead in beads:
            if unsaved_endings(run.project, bead):
                holder = f"standing:{run.label}"
                with leased_standing_store(run.project, holder=holder) as store:
                    store.save_endings(run.project, bead.id)
                    store.publish()
    except (StandingRefusal, StandingStoreError) as exc:
        _logger.warning("Could not save how agents of %s ended: %s", run.label, exc)


def _is_active(run: OpenRun) -> bool:
    """Return whether the job run still starts agents or waits for them."""
    from .chop_batch_recovery import pending_batch_for_run

    entry = state.read_chop_run(run.routine, run.job, run.run_id)
    return entry is not None and (
        entry.status in state.ACTIVE_CHOP_RUN_STATUSES
        or pending_batch_for_run(run.routine, run.job, run.run_id) is not None
    )


def _settle(
    run: OpenRun,
    chop: ChopConfig,
    agents: RunAgents,
    check: Callable[..., StandingCheck],
) -> _OpenQuestion | None:
    """Settle *run*, or return why that is not possible yet."""
    if not run.observe and _is_over(run):
        return None
    if missing := _missing_commit(run, chop, agents.commits):
        return _OpenQuestion(missing)
    checked = check(project=run.project)
    findings = checked.findings
    if findings is None:
        return _OpenQuestion(checked.reason, checked.undecided)
    if findings and not checked.itemized and run.items != [run.project]:
        return _OpenQuestion("the job does not name its findings any more")
    if run.observe:
        from .standing_observe import observe_end

        entry = state.read_chop_run(run.routine, run.job, run.run_id)
        today = "unknown" if entry is None else entry.status
        observe_end(run, _end_of(run, agents), findings, today=today)
        run.forget()
        return None

    holder = f"standing:{run.label}"
    with leased_standing_store(run.project, holder=holder) as store:
        task = find_standing_task(store.beads_dir, run.key)
        history = [] if task is None else recent_runs(store.beads_dir, task, chop.runs)
        bead = _bead_of(run, history)
        if task is None or bead is None:
            return _OpenQuestion(f"its bead is not in the store of {run.project}")
        if bead.status is Status.CLOSED:
            store.save_endings(run.project, bead.id)
            store.publish()
            _finish(run, task, bead)
            return None
        decision = decide_verdict(
            task,
            [other for other in history if other.id != bead.id],
            project=run.project,
            items=run.items,
            end=_end_of(run, agents, bead),
            findings=findings,
        )
        if decision["verdict"] is None:
            return _OpenQuestion(str(decision["reason"]))
        # A crash after the write must still lead to the notices.
        run = replace(run, decision=decision)
        run.save()
        store.save_endings(run.project, bead.id)
        bead = store.settle(bead, _settlement(run, decision, findings, agents.commits))
    _finish(run, task, bead)
    return None


def _tend_review(
    run: OpenRun, chop: ChopConfig, check: Callable[..., StandingCheck]
) -> None:
    """Judge a run that a person reviews, once the plugin has closed its bead."""
    task, history = _published(run)
    bead = None if task is None else unjudged_bead(run, task, history)
    if task is None or bead is None:
        return
    try:
        open_question = _judge(run, chop, task, bead, history, check)
    except (StandingRefusal, StandingStoreError) as exc:
        open_question = _OpenQuestion(str(exc))
    if open_question:
        _note_question(run, open_question.reason)
        ended_at = closed_at(bead).isoformat()
        if _is_due(ended_at, open_question.notice_after):
            age = bead_age_label(ended_at)
            tell_unjudged(task, bead, age, open_question.reason)


def _judge(
    run: OpenRun,
    chop: ChopConfig,
    task: Issue,
    bead: Issue,
    history: list[Issue],
    check: Callable[..., StandingCheck],
) -> _OpenQuestion | None:
    """Give *bead* its verdict, or return why that is not possible yet.

    The bead belongs to the review plugin and is closed already, so the verdict
    goes into its type fields.
    """
    if run.decision is None or run.decision["bead"] != verdict_key(bead):
        agents = look_at_agents(run.project, bead.id, _started_at(bead))
        if agents.working:
            return _OpenQuestion("its agent has not ended yet")
        if question := agents.gap or _missing_commit(run, chop, agents.commits):
            return _OpenQuestion(question)
        checked = check(project=run.project)
        if checked.findings is None:
            return _OpenQuestion(checked.reason, checked.undecided)
        if checked.findings and not checked.itemized and run.items != [run.project]:
            return _OpenQuestion("the job does not name its findings any more")
        decision = decide_verdict(
            task,
            [other for other in history if other.id != bead.id],
            project=run.project,
            items=run.items,
            end="completed",
            findings=checked.findings,
        )
        if decision["verdict"] is None:
            return _OpenQuestion(str(decision["reason"]))
        run = decided(run, bead, decision)
    decision = run.decision or {}
    holder = f"standing:{run.label}"
    with leased_standing_store(run.project, holder=holder) as store:
        store.store_verdict(bead, verdict_fields(run, decision))
        if decision["pause"] and task.status is not Status.CLOSED:
            store.pause(task, _PAUSE_REASON)
        store.publish()
    save_verdict(run, bead, decision)
    if decision["newly_set_aside"]:
        tell_set_aside(task, bead, decision["newly_set_aside"])
    if decision["pause"]:
        tell_paused(task, bead, _PAUSE_REASON)
    state.append_chop_run_output(
        run.routine,
        run.job,
        run.run_id,
        f"Standing task: {bead.id} ended as {decision['verdict']}: "
        f"{decision['reason']}\n",
    )
    if decision["verdict"] == "fixed":
        run.forget()
    # Otherwise a person may send the work back, and its next bead counts, too.
    return None


def _started_at(bead: Issue) -> str:
    return datetime.fromisoformat(bead.created_at).isoformat()


def _is_over(run: OpenRun) -> bool:
    """Finish a run that is closed already, by a person or by an earlier tick."""
    task, history = _published(run)
    bead = _bead_of(run, history)
    if task is None or bead is None or bead.status is not Status.CLOSED:
        return False
    _save_endings(run)
    _finish(run, task, bead)
    return True


def _finish(run: OpenRun, task: Issue, bead: Issue) -> None:
    """Tell a person what they have to know about a settled run, and let it go."""
    decision = run.decision
    if decision is None or decision["verdict"] != bead.task_type_fields.get("verdict"):
        run_says = "was closed by a person"
    else:
        run_says = f"ended as {decision['verdict']}: {decision['reason']}"
        if decision["newly_set_aside"]:
            tell_set_aside(task, bead, decision["newly_set_aside"])
        if decision["pause"]:
            tell_paused(task, bead, _PAUSE_REASON)
    state.append_chop_run_output(
        run.routine, run.job, run.run_id, f"Standing task: run {bead.id} {run_says}\n"
    )
    run.forget()


def _end_of(run: OpenRun, agents: RunAgents, bead: Issue | None = None) -> RunEnd:
    """Return how the launch as a whole ended.

    An agent of it that never showed up has no turn. Only the job run knows. One
    whose turns are gone can still have its ending on *bead*.
    """
    here = {agent.name for agent in agents.agents}
    gone = [
        saved_end(saved)
        for saved in (bead.contributions if bead else [])
        if saved.agent not in here
    ]
    end = end_of_all([*(agent.end for agent in agents.agents), *gone])
    entry = state.read_chop_run(run.routine, run.job, run.run_id)
    endings = (agents.endings or {}).values()
    if (
        end == "completed"
        and entry is not None
        and entry.status == "action_failed"
        and all(ending.succeeded for ending in endings)
        and "failed" not in gone
        and not (gone and len(here) + len(gone) >= len(entry.launches))
    ):
        return "interrupted"
    return end


def _missing_commit(
    run: OpenRun, chop: ChopConfig, commits: tuple[LandedCommit, ...]
) -> str:
    """Return which commit of the run the checked checkout does not have yet."""
    from .chop_policy_snapshots import project_checkout, run_git

    own = [commit.sha for commit in commits if commit.repo == run.project]
    if not own:
        return ""
    target = str(chop.target.get("workspace_dir") or "")
    checkout = Path(target).expanduser() if target else project_checkout(run.project)
    if checkout is None:
        return f"{run.project} has no checkout here"
    for sha in own:
        try:
            run_git(checkout, "merge-base", "--is-ancestor", sha, "HEAD")
        except (OSError, RuntimeError):
            return f"{checkout} does not have commit {sha[:10]} of the run yet"
    return ""


# --- What the run's return says ----------------------------------------------------


def _settlement(
    run: OpenRun,
    decision: Mapping[str, Any],
    findings: list[dict[str, Any]],
    commits: tuple[LandedCommit, ...],
) -> dict[str, Any]:
    shas = list(dict.fromkeys(commit.sha for commit in commits))[:_MAX_EVIDENCE]
    return {
        "verdict": decision["verdict"],
        "summary": _summary(run, findings),
        "verify": f"Check again with sase axe job run '{run.job}' -L {run.routine} -n.",
        "evidence": shas,
        "no_evidence": None if shas else "The run landed no commit.",
        "missed_items": decision["missed_items"],
        "recorded_by": run.label,
        "pause_reason": _PAUSE_REASON if decision["pause"] else None,
    }


def _summary(run: OpenRun, findings: list[dict[str, Any]]) -> str:
    """Compare the evidence from before the run with that of the fresh check."""
    now = {finding["item"]: str(finding["evidence"]) for finding in findings}
    before = {finding["item"]: str(finding["evidence"]) for finding in run.findings}
    if run.items == [run.project]:
        # The evidence is only what the job said when it proposed the launch.
        return "the check still fails" if now else "the check passes again"
    changes = {item: _change(was, now.get(item)) for item, was in before.items()}
    if len(changes) == 1:
        return changes[run.items[0]]
    left = [f"{item}: {change}" for item, change in changes.items() if item in now]
    gone = f"{len(changes) - len(left)} of {len(changes)} no longer found"
    return "; ".join([gone, *left])


def _change(was: str, now: str | None) -> str:
    """Put two pieces of evidence into one, such as ``739 → 712 lines``."""
    if now is None:
        return f"no longer found, was {was}" if was else "no longer found"
    if not was or was == now:
        return f"still {now}"
    counts = [re.fullmatch(r"([\d,.]+)( .+)?", text) for text in (was, now)]
    if counts[0] and counts[1] and counts[0][2] == counts[1][2]:
        return f"{counts[0][1]} → {now}"
    return f"{was} → {now}"


# --- What a person hears while a run is open ----------------------------------------


def _watch_queue(run: OpenRun) -> None:
    """Tell a person when no agent has started for too long, and why."""
    if run.seen_started or "queued" in run.noticed or not _is_due(run.started_at):
        return
    agents = look_at_agents(run.project, run.run_id, run.started_at)
    if agents.started:
        replace(run, seen_started=True).save()
        return
    _, history = _published(run)
    bead = _bead_of(run, history)
    if agents.gap or bead is None or bead.status is Status.CLOSED:
        return
    waits = agents.waits or queued_launches(run.project, bead.id)
    tell_queued(bead, bead_age_label(run.started_at), waits)
    replace(run, noticed=[*run.noticed, "queued"]).save()


def _report_silence(run: OpenRun, question: _OpenQuestion) -> None:
    """Note why a run is not settled, and tell a person after too long."""
    run = _note_question(run, question.reason)
    if run.observe or "unsettled" in run.noticed:
        return
    if not _is_due(run.ended_at, question.notice_after):
        return
    _, history = _published(run)
    bead = _bead_of(run, history)
    if bead is not None:
        tell_unsettled(bead, bead_age_label(run.ended_at), question.reason)
        replace(run, noticed=[*run.noticed, "unsettled"]).save()


def _note_question(run: OpenRun, reason: str) -> OpenRun:
    """Write to the job run why its run has no verdict, unless it says so already."""
    # The try that failed may have saved its decision before that.
    run = open_run(run.routine, run.job, run.run_id) or run
    if run.last_question != reason:
        run = replace(run, last_question=reason)
        run.save()
        state.append_chop_run_output(
            run.routine, run.job, run.run_id, f"Standing task: not settled: {reason}\n"
        )
    return run


def _published(run: OpenRun) -> tuple[Issue | None, list[Issue]]:
    """Return the run's task and its newest runs, as people see them."""
    from sase.bead.store_locator import canonical_beads_dir_for_project
    from sase.core.bead_read_facade import run_page

    try:
        beads_dir = canonical_beads_dir_for_project(run.project)
        task = None if beads_dir is None else find_standing_task(beads_dir, run.key)
        if beads_dir is None or task is None:
            return None, []
        return task, run_page(beads_dir, task.id, limit=HISTORY_RUNS)[1]
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        raise StandingStoreError(f"the bead store cannot be read: {exc}") from exc


def _bead_of(run: OpenRun, history: list[Issue]) -> Issue | None:
    return next(
        (bead for bead in history if bead.external_ref == run.external_ref), None
    )


def _is_due(since: str, after: timedelta = _NOTICE_AFTER) -> bool:
    return bool(since) and _now() - datetime.fromisoformat(since) >= after


def _now() -> datetime:
    return datetime.now(UTC)


__all__ = ["tend_open_runs"]
