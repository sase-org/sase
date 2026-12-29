"""CLI for planned Linux restarts, recovery status, and resuming paused work."""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from dataclasses import asdict
from typing import Any

from rich.console import Console

from sase.agent.status_buckets import REBOOT_PAUSED_STATUS
from sase.core.agent_identity_facade import present_agent_name
from sase.core.cli_duration import parse_cli_duration
from sase.core.time import format_local
from sase.main._reboot_terminal import (
    TerminalRebootUI,
    exit_code_for_result,
    render_preview,
)
from sase.reboot.errors import RebootStoreError
from sase.reboot.operation import run_reboot
from sase.reboot.presentation import format_resume_outcomes
from sase.reboot.state import RebootState
from sase.reboot.status import AgentStatus, agent_statuses, diagnostic, next_step
from sase.reboot.store import RebootStore


def handle_reboot_command(
    args: argparse.Namespace,
    *,
    store: RebootStore | None = None,
    deps: Any = None,
    tty_path: str = "/dev/tty",
) -> int:
    action_flags = _present_action_flags(args)
    if args.reboot_subcommand is not None:
        if action_flags:
            args._reboot_parser.error(
                f"{', '.join(action_flags)} cannot be used with status or resume"
            )
        return _handle_subcommand(args, store=store)

    wait_seconds = _parse_wait_seconds(args)
    if args.dry_run:
        from sase.footprint._cli import disable_active
        from sase.reboot.preview import preview_reboot

        # The CLI normally appends a usage record on exit, even on refusal.
        disable_active()
        preview = preview_reboot(store)
        render_preview(preview)
        return int(bool(preview.problems))

    with TerminalRebootUI(tty_path=tty_path) as ui:
        result = run_reboot(
            ui,
            yes=bool(args.yes),
            wait_seconds=wait_seconds,
            store=store,
            deps=deps,
        )
        ui.render_result(result)
        if result.restart_id and result.rollback and result.settled:
            (store or RebootStore()).mark_seen(result.restart_id)
    return exit_code_for_result(result)


def _present_action_flags(args: argparse.Namespace) -> list[str]:
    flags: list[str] = []
    if getattr(args, "dry_run", False):
        flags.append("--dry-run")
    if getattr(args, "wait", None) is not None:
        flags.append("--wait")
    if getattr(args, "yes", False):
        flags.append("--yes")
    return flags


def _parse_wait_seconds(args: argparse.Namespace) -> float:
    raw = getattr(args, "wait", None)
    if raw is None:
        return 0.0
    try:
        seconds, _ = parse_cli_duration(raw, flag="-w/--wait")
    except ValueError as exc:
        args._reboot_parser.error(str(exc))
    if not math.isfinite(seconds) or seconds <= 0:
        args._reboot_parser.error(
            "-w/--wait must be a finite duration greater than zero"
        )
    return seconds


def _handle_subcommand(
    args: argparse.Namespace, *, store: RebootStore | None = None
) -> int:
    store = store or RebootStore()
    try:
        state = store.read()
        agents = agent_statuses(state) if state else {}
    except (RebootStoreError, OSError, ValueError, KeyError, TypeError):
        # Deserialization errors may quote private data from a damaged file.
        error = "Cannot read this machine's restart record."
        if args.reboot_subcommand == "status" and args.json:
            _json(None, {}, error=error)
        else:
            print(error, file=sys.stderr)
            if args.reboot_subcommand == "resume":
                _emit_resume_result(False, error)
        return 1

    if args.reboot_subcommand == "status":
        if args.json:
            _json(state, agents)
        else:
            _show(state, agents)
        return 0
    return _resume(store, state, agents, args.name)


def _json(
    state: RebootState | None,
    agents: dict[str, AgentStatus],
    *,
    error: str | None = None,
) -> None:
    record = state.record if state and state.record else {}
    print(
        json.dumps(
            {
                "schema_version": 1,
                "status": "error" if error else record.get("state", "no_history"),
                "error": error,
                "host": state.host if state else None,
                "restart_id": record.get("restart_id"),
                "kind": record.get("kind"),
                "note": diagnostic(record.get("note")),
                "next_step": next_step(state) if state else None,
                "booted_at": record.get("booted_at"),
                "scan_complete": not state.unhandled_boot_ids
                if state and record
                else None,
                "agents": [asdict(agent) for agent in agents.values()],
            },
            indent=2,
        )
    )


def _show(state: RebootState | None, agents: dict[str, AgentStatus]) -> None:
    if not state or not state.record:
        print("No restart recorded on this machine.")
        return
    record = state.record
    console = Console(markup=False, highlight=False, soft_wrap=True)
    console.print(
        f"{state.host} · {record['kind']} restart {record['restart_id']} · {record['state']}",
        style="bold",
    )
    if record.get("booted_at"):
        console.print(
            f"Booted {format_local(record['booted_at'], '%Y-%m-%d %H:%M:%S %Z')}"
        )
    if note := diagnostic(record.get("note")):
        console.print(note)
    if step := next_step(state):
        console.print(step, style="yellow")
    if state.unhandled_boot_ids:
        console.print("Scan incomplete. More agents may appear.", style="yellow")
    elif not agents:
        console.print("No affected agents.")
    for agent in agents.values():
        label = (
            REBOOT_PAUSED_STATUS
            if agent.status == "paused"
            else agent.status.replace("_", " ")
        )
        style = {"back": "green", "needs_you": "yellow", "paused": "cyan"}.get(
            agent.status
        )
        console.print(f"{agent.name} · {label} — {agent.text}", style=style)
        if agent.restart_id != record["restart_id"]:
            console.print(f"  Carried from {agent.restart_id}.")
        if agent.note:
            console.print(f"  {agent.note}")
        if agent.save_state == "verified":
            console.print("  Snapshot verified.")
        for warning in agent.warnings:
            console.print(f"  {warning}", style="yellow")
        if agent.expires_at is not None:
            deadline = format_local(agent.expires_at, "%Y-%m-%d %H:%M:%S %Z")
            console.print(f"  Workspace hold expires {deadline}.")
        if agent.warning_error:
            console.print(
                f"  Expiry warning failed — {agent.warning_error}", style="yellow"
            )
        if agent.command:
            console.print(f"  {agent.command}", style="bold")
        elif agent.action == "wait":
            console.print("  Wait for recovery and check sase reboot status again.")


def _resume(
    store: RebootStore,
    state: RebootState | None,
    agents: dict[str, AgentStatus],
    name: str | None,
) -> int:
    from sase.reboot.readiness import Readiness
    from sase.reboot.successor import continue_turn

    # Freeze both the set of candidates and their exact holds before any
    # effects. Never reselect by name after another agent has started.
    wanted = present_agent_name(name) if name is not None else None
    targets = []
    for key, agent in agents.items():
        assert state
        row = state.agent_row(key)
        if not row.get("hold") or row["state"] != "held":
            continue
        if wanted is None or agent.name == wanted:
            targets.append((key, agent, row["hold"]))
    if wanted is not None and len(targets) != 1:
        reason = (
            "Ambiguous agent name." if targets else "No matching local reboot pause."
        )
        print(f"Refused. {reason} Check sase reboot status.", file=sys.stderr)
        return 1
    if not targets:
        print("No paused agents to resume.")
        _emit_resume_result(True, format_resume_outcomes([]))
        return 0

    # The TUI's key counts and continues only what needs no look first. It has
    # already said so, and an agent that it leaves alone is not a failure.
    leave_warned = wanted is None and _leaves_warned()
    readiness = Readiness()
    failed = False
    outcomes: list[tuple[str, str | None]] = []
    for key, agent, hold in targets:
        if agent.action != "resume":
            label = "refused" if wanted is not None else "skipped"
            print(
                f"{agent.name} · {label} — {agent.status.replace('_', ' ')}. {agent.text}"
            )
            failed |= not leave_warned
            continue
        if leave_warned and not agent.continues_in_bulk:
            print(
                f"{agent.name} · skipped — {' '.join(agent.warnings)} "
                f"Then run {agent.command}"
            )
            continue
        for warning in agent.warnings:
            print(f"{agent.name} · {warning}", flush=True)
        try:
            result = continue_turn(store, key, resume=hold, readiness=readiness)
        except Exception:  # One broken hold must not prevent the rest of a batch.
            print(f"{agent.name} · failed — check sase reboot status before retrying.")
            outcomes.append(("failed", None))
            failed = True
            continue
        label = {
            "back": "continued",
            "starting": "queued",
            "deferred": "deferred",
            "not_started": "deferred",
            "left": "refused",
        }[result.outcome]
        note = diagnostic(result.note)
        print(f"{agent.name} · {label}" + (f" — {note}" if note else ""))
        outcomes.append((result.outcome, note))
        failed |= result.outcome == "left"
    _emit_resume_result(not failed, format_resume_outcomes(outcomes))
    return int(failed)


def _leaves_warned() -> bool:
    from sase.ops.cli import load_request
    from sase.ops.models import OPERATION_ENV
    from sase.ops.names import REBOOT_RESUME

    return (
        os.environ.get(OPERATION_ENV) == REBOOT_RESUME
        and load_request(REBOOT_RESUME).payload.get("leave_warned") is True
    )


def _emit_resume_result(success: bool, message: str) -> None:
    """Answer the TUI. Inside any other proc, its result file is not ours."""
    from sase.ops.cli import emit_operation_result
    from sase.ops.models import OPERATION_ENV
    from sase.ops.names import REBOOT_RESUME

    if os.environ.get(OPERATION_ENV) == REBOOT_RESUME:
        emit_operation_result(
            operation=REBOOT_RESUME,
            success=success,
            message=message,
            error=None if success else message,
        )
