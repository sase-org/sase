"""Launch argument parser definitions for bead subcommands."""

from __future__ import annotations

import argparse
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.macro.queue_directive import QueueCapacity

__all__ = ["register_bead_onboard_parser", "register_bead_work_parser"]


def _queue_capacity_arg(value: str) -> QueueCapacity:
    from sase.macro.queue_directive import validate_queue_capacity_or_multiplier

    try:
        return validate_queue_capacity_or_multiplier(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _queue_weight_arg(value: str) -> float:
    from sase.macro.queue_directive import validate_queue_weight

    try:
        return validate_queue_weight(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def register_bead_onboard_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead onboard``."""
    subparsers.add_parser("onboard", help="Show quick-start guide")


def register_bead_work_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead work``."""
    parser = subparsers.add_parser(
        "work",
        help="Launch agents for epic or task beads, or for plan files",
        description=(
            "Launch one or more existing epic or standalone task beads, Markdown "
            "plans, or an ordered mix of them. Each target is processed "
            "completely before the next begins, and the command stops at the "
            "first error while preserving earlier side effects.\n\n"
            "An epic launch schedules its phase and land agents. A task launch "
            "starts one deterministic worker. An epic or legend plan is "
            "validated, archived into the SDD store, compiled into a bead DAG, "
            "and launched, and a repeated launch resumes from its bead_id link. "
            "A tale plan starts one coder on its task bead, also when an earlier "
            "coder failed or never started. If nobody approved the tale yet, the "
            "launch approves it. A task that already has a running agent gets no "
            "second one."
        ),
        epilog=(
            "Examples:\n"
            "  sase bead work sase-64\n"
            "  sase bead work sase-64 --capacity 20/32 --yes\n"
            "  sase bead work sase-64 --queue '0.5x, priority=20, role=worker' --yes\n"
            "  sase bead work sase-64 --urgency 2 --yes\n"
            "  sase bead work sase-task --yes\n"
            "  sase bead work sase-64 sase-task --yes\n"
            "  sase bead work plan:202612/my_tale.md --dry-run\n"
            "  sase bead work plan:202612/my_tale.md --yes\n"
            "  sase bead work ./my_tale.md --wait sase-s7.2\n"
            "  sase bead work ./epic_plan.md --dry-run\n"
            "  sase bead work ./epic_plan.md --parent sase-64.2 --yes\n"
            "  sase bead work ./epic_plan.md --parent top-level --yes\n"
            "  sase bead work ./epic_plan.md --wait sase-s7.2,bead=sase-64.3 --yes\n"
            "  sase bead work ./epic_plan.md --yes\n"
            "  sase bead work ./epic_plan.md sase-task --yes\n"
            "  sase bead work ./epic_plan.md ./followup_plan.md --yes-to-all\n"
            "  sase bead work ./epic_plan.md --yes-to-all\n"
            "  sase bead work ./epic_plan.md --json"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "target",
        nargs="+",
        metavar="TARGET",
        help=(
            "One or more targets, processed in order: a full or shorthand "
            "epic or task bead ID, the path of an epic, legend, or tale plan, "
            "or a tale's plan reference (plan:202612/x.md) or file name (x.md)"
        ),
    )
    parser.add_argument(
        "-a",
        "--artifacts-dir",
        metavar="DIR",
        help=(
            "Epic and legend plans only: planner artifacts directory to "
            "back-fill after an approved epic launch"
        ),
    )
    parser.add_argument(
        "-c",
        "--capacity",
        metavar="N|Mx|A/B",
        type=_queue_capacity_arg,
        help=(
            "Epic targets only: per-launch weighted-load capacity budget. "
            "Use whole units N (at least 1), a multiplier Mx (0.6x), or a "
            "fraction A/B (3/4, both parts 1 to 1000). Multipliers and fractions "
            "scale with this machine's max_running_agents while an agent waits. "
            "A budget of 1 waits for "
            "zero load when the agent weighs at least 1. Smaller agents can "
            "share the budget."
        ),
    )
    parser.add_argument(
        "-C",
        "--cl-name",
        metavar="NAME",
        help=(
            "Epic and legend plans only: Patch name for the approved epic "
            "completion notification"
        ),
    )
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help=(
            "Validate and preview the launch (waves for an epic, the prompt for "
            "a tale or task) without changing files, beads, or agents"
        ),
    )
    parser.add_argument(
        "--expect-prompt-snapshot",
        action="store_true",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help=(
            "Print one machine-readable result object per processed target; "
            "multi-target output is JSON Lines; implies --yes-to-all, so no "
            "confirmation prompt is shown"
        ),
    )
    parser.add_argument(
        "--launch-feedback",
        metavar="TEXT",
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "-P",
        "--no-push",
        action="store_true",
        help=(
            "Commit plan or bead state locally but skip post-commit pushes; "
            "refused for a tale that the launch would approve"
        ),
    )
    parser.add_argument(
        "-p",
        "--parent",
        metavar="ID|top-level",
        help=(
            "Override a plan file's parent_bead with a full or shorthand ID; "
            "use 'top-level' to create an unparented epic"
        ),
    )
    parser.add_argument(
        "-q",
        "--queue",
        action="append",
        metavar="SPEC",
        help=(
            "Epic targets only. Queue settings for the agents of one role, "
            "written as inside %%queue(...), such as '0.5x, role=worker'. role= "
            "is required; use --capacity and --weight for every agent. The phases, "
            "the lander, their coders, and epics that they start follow it. "
            "Repeat for more roles."
        ),
    )
    parser.add_argument(
        "-u",
        "--urgency",
        metavar="LEVEL",
        type=int,
        help=(
            "Urgency level of the work, such as 2, for any kind of target. It "
            "reaches every agent of an epic or swarm and all that they start, and "
            "it replaces the planner's level. Your 'urgency:' config sets the "
            "levels. Omit to keep the planner's level or the default"
        ),
    )
    parser.add_argument(
        "-w",
        "--wait",
        metavar="SPEC",
        help=(
            "Comma-separated agent names, turn=<agent>, bead=<id>, and "
            "hood=<name> entries the launched phases or the tale's coder wait for"
        ),
    )
    parser.add_argument(
        "-W",
        "--weight",
        metavar="W",
        type=_queue_weight_arg,
        help=(
            "Epic targets only. Set the runner units held by each phase and "
            "the lander. W must be finite and non-negative. Use 0 for no load. "
            "Omit to keep the macro or role weight."
        ),
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip only the launch confirmation prompt",
    )
    parser.add_argument(
        "-Y",
        "--yes-to-all",
        action="store_true",
        help="Skip both destructive-cleanup and launch confirmation prompts",
    )
