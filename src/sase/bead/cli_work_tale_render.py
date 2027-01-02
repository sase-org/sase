"""What ``sase bead work`` prints about one tale plan."""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING

from sase.core.term_color import should_colorize

if TYPE_CHECKING:
    from rich.console import Console

    from sase.bead.cli_work_tale_checks import TaleLaunch, TaleRunning
    from sase.main.plan_direct_approval_run import DirectApprovalOutcome


def _console() -> Console:
    from rich.console import Console

    color = should_colorize(sys.stdout)
    return Console(
        file=sys.stdout,
        highlight=False,
        markup=False,
        soft_wrap=True,
        force_terminal=color,
        no_color=not color,
    )


def _row(out: Console, label: str, value: str) -> None:
    from rich.text import Text

    out.print(Text.assemble("  ", (f"{label:<6}", "dim"), f"  {value}"))


def render_tale_summary(
    launch: TaleLaunch, *, wait: str | None, urgency: int | None
) -> None:
    """Print whom a launch would start, for which task and plan."""
    from rich.text import Text

    approval = launch.approval
    issue = launch.task.issue
    out = _console()
    out.print(
        Text.assemble(
            ("Tale plan", "bold cyan"), "  ", (approval.title or approval.name, "bold")
        )
    )
    kind = f"{issue.task_type.capitalize()} task" if issue.task_type else "task"
    _row(out, "task", f"{issue.id} · {issue.status.value.replace('_', ' ')} · {kind}")
    _row(out, "plan", f"{launch.plan_label} · {_approval_state(launch)}")
    if approval.recovery is None:
        from sase.sdd._plan_display_decisions import format_decision_value

        for name, value in approval.decide_values.items():
            _row(out, "answer", f"{name} = {format_decision_value(value)} (default)")
    _row(out, "before", _before(launch))
    if (owner := _replaced_owner(launch)) is not None:
        _row(out, "owner", f"{owner} → the new agent, which takes the task over")
    _row(out, "coder", _coder(launch))
    if wait:
        _row(out, "waits", wait)
    if urgency is not None:
        _row(out, "level", _urgency(urgency))


def _urgency(level: int) -> str:
    from sase.bead.work_queue_capacity import read_machine_limit
    from sase.core.runner_slots.urgency import urgency_level_views

    views = urgency_level_views(read_machine_limit())
    return next((str(view) for view in views if view.level == level), f"U{level}")


def _approval_state(launch: TaleLaunch) -> str:
    recovery = launch.approval.recovery
    if recovery is None:
        return "not approved yet · launching approves it"
    return f"approved {recovery.approved_age}".rstrip()


def _before(launch: TaleLaunch) -> str:
    from sase.main.plan_direct_approval_recovery import earlier_coders

    binding = launch.approval.request.bead_work
    earlier = earlier_coders(
        launch.approval.recovery,
        () if binding is None else binding.earlier_agents,
        launch.approval.planner,
    )
    return ", ".join(earlier) or "no coder found"


def _replaced_owner(launch: TaleLaunch) -> str | None:
    """Return the agent that loses the task, if the launch changes its owner."""
    from sase.bead.takeover import BeadClaimer, bead_holder, held_by_another_agent

    placement = launch.approval.placement
    session = placement.agent_session if placement.mode == "session" else None
    issue = launch.task.issue
    if not held_by_another_agent(issue, BeadClaimer(None, session)):
        return None
    return bead_holder(issue)


def _coder(launch: TaleLaunch) -> str:
    from sase.macro._directive_edit_model import format_model_directive

    approval = launch.approval
    placement = approval.placement
    who = (
        f"new agent in session {placement.agent_session}"
        if placement.mode == "session"
        else "new agent"
    )
    model = approval.model_directive
    shown = f" · {format_model_directive(model)}" if model else ""
    return f"{who} on {launch.task.issue.id}{shown}"


def render_tale_dry_run(launch: TaleLaunch) -> None:
    """Print the prompt that a real launch would start the coder with."""
    print("\n--- Coder prompt (dry run) ---")
    print(launch.approval.coder_prompt_preview)
    print("\nNothing was changed. Run it without -n/--dry-run to launch.")


def render_tale_running(running: TaleRunning, *, dry_run: bool) -> None:
    """Say who already works on the task."""
    end = "a real launch would start no agent" if dry_run else "no agent was launched"
    print(
        f"Task {running.task.issue.id} is already running as {running.agent_name} "
        f"({running.state}); {end}."
    )


def render_tale_launched(launch: TaleLaunch, outcome: DirectApprovalOutcome) -> None:
    """Print the agent that was started, and what did not go as planned."""
    coder = outcome.coder
    assert coder is not None
    name = coder.agent_name or f"PID {coder.pid}"
    if launch.approval.recovery is None:
        print(f"✓ Approved {outcome.plan_ref}")
    print(
        f"✓ Launched agent {name} for task {launch.task.issue.id} — "
        f"{launch.approval.title or launch.approval.name} "
        f"(workspace {coder.workspace_num})"
    )
    if coder.agent_name:
        print(f"  Follow it with: sase agent show {coder.agent_name}")


__all__ = [
    "render_tale_dry_run",
    "render_tale_launched",
    "render_tale_running",
    "render_tale_summary",
]
