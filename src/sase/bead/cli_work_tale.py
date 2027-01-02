"""Start the coder of a tale plan for ``sase bead work <plan>``.

An epic or legend file goes through ``cli_work_from_plan``, which creates beads and
launches an agent for each phase. A tale has its task bead already, so this starts
one coder on that bead, through the same code as ``sase plan approve``. A tale that
nobody approved yet is approved by the launch.
"""

from __future__ import annotations

from collections.abc import Callable
import contextlib
from dataclasses import dataclass, replace
import io
import json
import os
from pathlib import Path
import shlex
import sys
from typing import TYPE_CHECKING, Any, Literal

from sase.agent.start_refusal import StartRefusedError
from sase.bead.cli_work_tale_checks import (
    TaleChecks,
    TaleLaunch,
    TaleRunning,
    TaleTask,
    refused_or_running,
)
from sase.bead.cli_work_tale_lookup import TaleWorkError, find_plan_file
from sase.bead.work_queue_flags import urgency_flags
from sase.bead.cli_work_tale_render import (
    render_tale_dry_run,
    render_tale_launched,
    render_tale_running,
    render_tale_summary,
)

if TYPE_CHECKING:
    from sase.macro.directive_edit import PromptWaitDirective
    from sase.main.plan_direct_approval import DirectApprovalPlan
    from sase.main.plan_direct_approval_run import DirectApprovalOutcome

type TaleLaunchState = Literal["launched", "already_running", "declined", "dry_run"]


@dataclass(frozen=True)
class TaleWorkOptions:
    """The options of one ``sase bead work`` command that a tale understands."""

    dry_run: bool = False
    confirmed: bool = False
    no_push: bool = False
    wait: PromptWaitDirective | None = None
    wait_text: str | None = None
    urgency: int | None = None
    inapplicable: tuple[str, ...] = ()
    """The given options that only an epic or legend plan has a use for."""


@dataclass(frozen=True)
class _TaleWorkResult:
    """Outcome of one tale launch request."""

    task_id: str
    plan: str
    project: str
    launch_state: TaleLaunchState
    agent_name: str = ""
    dry_run: bool = False
    workspace_num: int | None = None
    warnings: tuple[str, ...] = ()
    urgency: int | None = None

    def to_json(self) -> dict[str, object]:
        payload: dict[str, object] = {
            "ok": True,
            "mode": "plan_file",
            "tier": "tale",
            "dry_run": self.dry_run,
            "task_id": self.task_id,
            "plan": self.plan,
            "agent_name": self.agent_name,
            "launch_state": self.launch_state,
            "launched": self.launch_state == "launched",
            "workspace_num": self.workspace_num,
            "project": self.project,
        }
        if self.urgency is not None:
            payload["urgency"] = self.urgency
        if self.warnings:
            payload["warnings"] = list(self.warnings)
        return payload


class _LaunchStoppedError(StartRefusedError):
    """Something changed right before the coder would have started."""

    loop_outcome = "failed"


def find_tale(target: str) -> Path | None:
    """Return the tale that *target* names, or ``None`` if it names no tale."""
    from sase.sdd.plan_tiers import read_plan_tier

    plan = find_plan_file(target).path
    return plan if plan is not None and read_plan_tier(plan) == "tale" else None


def handle_tale_work(
    target: str,
    plan: Path,
    options: TaleWorkOptions,
    *,
    json_output: bool,
    timer: contextlib.AbstractContextManager[Any],
) -> None:
    """Launch the coder of *plan* and report it. Exits if it was not possible."""
    # Only the result may reach standard output when a program reads it.
    output: contextlib.AbstractContextManager[Any] = (
        contextlib.redirect_stdout(io.StringIO())
        if json_output
        else contextlib.nullcontext()
    )
    try:
        with timer, output:
            result = _work_from_tale(target, plan, options)
    except TaleWorkError as exc:
        _report_error(exc, json_output=json_output)
        raise SystemExit(exc.exit_code) from exc
    if json_output:
        print(json.dumps(result.to_json(), sort_keys=True))
        return
    for warning in result.warnings:
        print(f"Warning: {warning}", file=sys.stderr)


def _report_error(exc: TaleWorkError, *, json_output: bool) -> None:
    if json_output:
        payload: dict[str, object] = {
            "ok": False,
            "mode": "plan_file",
            "tier": "tale",
            "error": str(exc),
        }
        if exc.resume_command is not None:
            payload["resume_command"] = exc.resume_command
        print(json.dumps(payload, sort_keys=True))
        return
    print(f"Error: {exc}", file=sys.stderr)
    if exc.resume_command is not None:
        print(f"Try again with:\n  {exc.resume_command}", file=sys.stderr)


def _work_from_tale(
    target: str, plan: Path, options: TaleWorkOptions
) -> _TaleWorkResult:
    """Check *plan*, show what would start, and start it once that is confirmed."""
    _require_usable_options(options)
    checks = TaleChecks(plan, wait=options.wait, urgency=options.urgency)
    found = checks.check()
    if isinstance(found, TaleRunning):
        return _already_running(found, target, dry_run=options.dry_run)
    if options.no_push and found.approval.recovery is None:
        raise TaleWorkError(
            "--no-push does not work here, because launching this plan approves it, "
            "and that commits and pushes it to the plan archive"
        )
    render_tale_summary(found, wait=options.wait_text, urgency=options.urgency)
    if options.dry_run:
        render_tale_dry_run(found)
        return _result(found, "dry_run", dry_run=True)
    if not options.confirmed and not _confirm():
        print("Aborted.")
        return _result(found, "declined")
    return _launch_locked(target, checks, found)


def _require_usable_options(options: TaleWorkOptions) -> None:
    if options.inapplicable:
        raise TaleWorkError(
            f"{', '.join(options.inapplicable)} only applies to an epic or legend plan"
        )
    if os.environ.get("SASE_AGENT") and not options.dry_run:
        raise TaleWorkError(
            "launching the coder of a tale must be done by the user, not from inside a "
            "running SASE agent. --dry-run works"
        )


def _confirm() -> bool:
    from sase.bead.cli_work_plan import confirm_launch

    answer = confirm_launch("this agent")
    if answer is None:
        raise TaleWorkError(
            "refusing agent launch with non-interactive stdin; re-run with "
            "--yes (or --yes-to-all) to proceed non-interactively"
        )
    return answer


def _launch_locked(
    target: str, checks: TaleChecks, confirmed: TaleLaunch
) -> _TaleWorkResult:
    """Check everything again under the project's launch lock, then launch."""
    from sase.bead.cli_work_from_plan_store import epic_plan_launch_lock
    from sase.bead.cli_work_from_plan_types import PlanFileWorkError
    from sase.bead.store_locator import open_bead_project_for_beads_dir

    with open_bead_project_for_beads_dir(confirmed.task.beads_dir) as project:
        root = project.root_dir
    try:
        with epic_plan_launch_lock(root, plan_file=target, op="tale plan launch"):
            current = checks.check()
            if isinstance(current, TaleRunning):
                return _already_running(current, target)
            if current.fingerprint != confirmed.fingerprint:
                raise TaleWorkError(
                    f"the plan, its approval or task {confirmed.task.issue.id} changed "
                    "after you saw the summary, so nothing was launched",
                    resume_command=_command(target, checks.urgency),
                )
            return _launch(target, checks, current)
    except PlanFileWorkError as exc:
        raise TaleWorkError(str(exc), resume_command=exc.resume_command) from exc


def _launch(target: str, checks: TaleChecks, launch: TaleLaunch) -> _TaleWorkResult:
    from sase._plan_approval_protocol import PlanApprovalActionError
    from sase.main.plan_direct_approval import DirectApprovalRefused
    from sase.main.plan_direct_approval_run import (
        execute_coder_recovery,
        execute_direct_approval,
    )

    guard = _SpawnGuard(checks, launch.task)
    approval = _with_guard(launch.approval, guard.check)
    execute = (
        execute_direct_approval if approval.recovery is None else execute_coder_recovery
    )
    try:
        outcome = execute(approval)
    except DirectApprovalRefused as exc:
        running = refused_or_running(launch.task, exc.refusal)
        return _already_running(running, target)
    except PlanApprovalActionError as exc:
        raise TaleWorkError(
            str(exc), resume_command=_command(target, checks.urgency)
        ) from exc

    if outcome.coder is None or outcome.incomplete:
        saved = _saved_approval(launch, outcome)
        if guard.running is not None:
            return replace(
                _already_running(guard.running, target),
                warnings=(*((saved,) if saved else ()), *outcome.warnings),
            )
        reason = (
            outcome.coder_error or "; ".join(outcome.warnings) or "no agent started"
        )
        notes = [note for note in outcome.warnings if note not in reason]
        raise TaleWorkError(
            "\n".join(
                [
                    f"no coder was started for task {launch.task.issue.id}: {reason}",
                    *([saved] if saved else []),
                    *notes,
                ]
            ),
            # The approval is saved now, so the plan has to be named by its copy.
            resume_command=_command(
                outcome.plan_ref if saved and outcome.saved_plan_path else target,
                checks.urgency,
            ),
        )
    render_tale_launched(launch, outcome)
    return _result(
        launch,
        "launched",
        agent_name=outcome.coder.agent_name or "",
        workspace_num=outcome.coder.workspace_num,
        plan=outcome.plan_ref or launch.plan_label,
        warnings=outcome.warnings,
    )


def _saved_approval(launch: TaleLaunch, outcome: DirectApprovalOutcome) -> str | None:
    """Say that a failed launch approved the plan all the same, if it did."""
    if launch.approval.recovery is not None:
        return None
    return (
        f"The plan is approved and committed as {outcome.plan_ref}, so the next launch "
        "only starts its coder."
    )


class _SpawnGuard:
    """Looks at the task and its agents once more before each attempt to start."""

    def __init__(self, checks: TaleChecks, confirmed: TaleTask) -> None:
        self._checks = checks
        self._confirmed = confirmed
        self.running: TaleRunning | None = None

    def check(self) -> None:
        try:
            current = self._checks.check_task()
        except TaleWorkError as exc:
            raise _LaunchStoppedError(str(exc)) from exc
        if isinstance(current, TaleRunning):
            self.running = current
            raise _LaunchStoppedError(
                f"{current.agent_name} started to work on {current.task.issue.id}"
            )
        before, now = self._confirmed.issue, current.issue
        if (before.id, before.title, before.description, before.assignee) != (
            now.id,
            now.title,
            now.description,
            now.assignee,
        ):
            raise _LaunchStoppedError(f"task {before.id} was changed meanwhile")


def _with_guard(
    approval: DirectApprovalPlan, check: Callable[[], None]
) -> DirectApprovalPlan:
    binding = approval.request.bead_work
    assert binding is not None
    return replace(
        approval,
        request=replace(
            approval.request, bead_work=replace(binding, before_spawn=check)
        ),
    )


def _command(target: str, urgency: int | None) -> str:
    return shlex.join(["sase", "bead", "work", target, *urgency_flags(urgency)])


def _already_running(
    running: TaleRunning, target: str, *, dry_run: bool = False
) -> _TaleWorkResult:
    render_tale_running(running, dry_run=dry_run)
    return _TaleWorkResult(
        task_id=running.task.issue.id,
        plan=target if target.startswith("plan:") else str(running.task.plan),
        project=running.task.project,
        launch_state="already_running",
        agent_name=running.agent_name,
        dry_run=dry_run,
    )


def _result(
    launch: TaleLaunch,
    state: TaleLaunchState,
    *,
    plan: str | None = None,
    agent_name: str = "",
    dry_run: bool = False,
    workspace_num: int | None = None,
    warnings: tuple[str, ...] = (),
) -> _TaleWorkResult:
    return _TaleWorkResult(
        task_id=launch.task.issue.id,
        plan=plan or launch.plan_label,
        project=launch.task.project,
        launch_state=state,
        agent_name=agent_name,
        dry_run=dry_run,
        workspace_num=workspace_num,
        warnings=warnings,
        urgency=launch.approval.request.urgency,
    )


__all__ = [
    "TaleWorkOptions",
    "find_tale",
    "handle_tale_work",
]
