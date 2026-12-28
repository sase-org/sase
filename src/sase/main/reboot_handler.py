"""CLI for inspecting this machine's last restart and resuming paused work."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict

from rich.console import Console

from sase.agent.status_buckets import REBOOT_PAUSED_STATUS
from sase.core.agent_identity_facade import present_agent_name
from sase.core.time import format_local
from sase.reboot.errors import RebootStoreError
from sase.reboot.state import RebootState
from sase.reboot.status import AgentStatus, agent_statuses, diagnostic, next_step
from sase.reboot.store import RebootStore


def handle_reboot_command(args: argparse.Namespace) -> int:
    if args.dry_run:
        from sase.footprint._cli import disable_active
        from sase.reboot.preview import preview_lines, preview_reboot

        if args.reboot_subcommand is not None:
            args._reboot_parser.error("--dry-run cannot be used with status or resume")
        # The CLI normally appends a usage record on exit, even on refusal.
        disable_active()
        preview = preview_reboot()
        print("\n".join(preview_lines(preview)))
        return int(bool(preview.problems))
    if args.reboot_subcommand is None:
        args._reboot_parser.print_help()
        return 0

    store = RebootStore()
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
        return 0

    readiness = Readiness()
    failed = False
    for key, agent, hold in targets:
        if agent.action != "resume":
            label = "refused" if wanted is not None else "skipped"
            print(
                f"{agent.name} · {label} — {agent.status.replace('_', ' ')}. {agent.text}"
            )
            failed = True
            continue
        for warning in agent.warnings:
            print(f"{agent.name} · {warning}", flush=True)
        try:
            result = continue_turn(store, key, resume=hold, readiness=readiness)
        except Exception:  # One broken hold must not prevent the rest of a batch.
            print(f"{agent.name} · failed — check sase reboot status before retrying.")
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
        failed |= result.outcome == "left"
    return int(failed)
