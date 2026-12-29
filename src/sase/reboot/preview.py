"""A read-only restart preview for both terminal and interactive callers."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable

from sase.config import discover_machine_names, get_agent_owner_identity
from sase.core.agent_identity_facade import AgentIdentitySnapshot, present_agent_name
from sase.reboot.facts import JudgedTurn
from sase.reboot.inventory import live_inventory
from sase.reboot.preflight import check_restart
from sase.reboot.preview_models import PreviewRow, RebootPreview
from sase.reboot.status import diagnostic
from sase.reboot.store import RebootStore


def preview_reboot(store: RebootStore | None = None) -> RebootPreview:
    """Inspect the machine once. No observation, reservation or agent effects."""
    check = check_restart(store or RebootStore())
    host = diagnostic(check.host) or "this machine"
    if check.state is None:
        return RebootPreview(host, None, check.problems)

    boot_id = check.state.boot.boot_id
    try:
        inventory = live_inventory(check.state)
        rows = display_rows(inventory.turns)
    except (OSError, RuntimeError, KeyError, ValueError, TypeError, OverflowError):
        # Never show exception text, which may quote private turn files.
        return RebootPreview(
            host,
            boot_id,
            (
                *check.problems,
                "Cannot inspect local work. Check access to SASE state and try again.",
            ),
        )
    return RebootPreview(
        host,
        boot_id,
        check.problems + inventory.problems,
        inventory.recover_agents,
        rows,
        inventory.turns,
        inventory_complete=not inventory.problems,
    )


def display_rows(turns: Iterable[JudgedTurn]) -> tuple[PreviewRow, ...]:
    """Return what may be shown of *turns*, in their order."""
    # Only local turns are present. Sidecar discovery would consult providers.
    identity = AgentIdentitySnapshot(
        get_agent_owner_identity(), discover_machine_names()
    )
    rows = []
    for turn in turns:
        name = diagnostic(turn.name)
        display = (
            present_agent_name(name, identity)
            if name and "/" not in name
            else "Unnamed turn"
        )
        verdict = turn.verdict
        group = verdict["verdict"]
        if verdict["reason"] == "waiting_for_answer":
            group = "approval"
        rows.append(
            PreviewRow(
                display, group, diagnostic(verdict["text"]) or "reason unavailable"
            )
        )
    return tuple(rows)


def preview_exceptions(
    preview: RebootPreview,
) -> Iterable[tuple[str, list[PreviewRow]]]:
    """Names and reasons to call out in both views, including disabled recovery."""
    groups = [
        ("unchanged", "Unchanged"),
        ("stay_stopped", "Stays stopped"),
        ("needs_user", "Needs you afterwards"),
    ]
    for group, title in groups:
        affected = [row for row in preview.rows if row.group == group]
        if group == "needs_user" and not preview.recover_agents:
            affected.extend(
                PreviewRow(row.name, group, "automatic recovery is off")
                for row in preview.rows
                if row.group in {"pause", "keep_place", "hand_over"}
            )
        if affected:
            yield title, affected


def preview_lines(preview: RebootPreview) -> list[str]:
    """Render only the display fields, including every exception by name."""
    lines = [f"Restart preview for {preview.host}"]
    if preview.recover_agents is not None:
        counts = Counter(row.group for row in preview.rows)
        if not preview.inventory_complete:
            lines.append("The list of local work is incomplete.")
        elif not preview.rows:
            lines.append("No active local agents, commands or approvals.")
        if preview.rows or preview.inventory_complete:
            lines.append(
                f"Working {counts['pause']} · Waiting or queued {counts['keep_place']} · "
                f"Finishing {counts['finish_first']} · Command handover {counts['hand_over']} · "
                f"Approvals unchanged {counts['approval']}"
            )
        if not preview.recover_agents:
            lines.append(
                "Automatic recovery is off (reboot.recover_agents). No agents will restart automatically."
            )
        elif counts["pause"] or counts["keep_place"]:
            lines.append(
                "Working agents pause and continue in place. Waiting agents keep their place."
            )
        if counts["finish_first"]:
            lines.append(
                "SASE waits for commits and other finishing work before pausing agents."
            )
        if counts["hand_over"] and preview.recover_agents:
            lines.append(
                "Watched commands may be interrupted. Follow-up agents get an unknown result. "
                "SASE never commits on an unknown result."
            )
        for title, affected in preview_exceptions(preview):
            lines.append(f"{title} ({len(affected)})")
            lines.extend(f"  {row.name} — {row.text}" for row in affected)
    if preview.problems:
        lines.append("Cannot restart")
        lines.extend(f"  {problem}" for problem in preview.problems)
    return lines
