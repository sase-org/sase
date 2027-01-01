"""``sase agent list`` — list running (and optionally completed) agents."""

from __future__ import annotations

import argparse
import json
import sys

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from sase.agent.status_buckets import REBOOT_PAUSED_STATUS
from sase.agents.status_style import agent_status_text
from sase.integrations.agent_list_entries import AgentListEntry, agent_list_entries
from sase.monitor_status import monitor_status_pair
from sase.project_display_names import (
    project_display_name_for,
    humanize_vcs_refs_in_text,
)


def _get_provider_colors() -> dict[str, str]:
    """Return provider colours from plugin metadata and family defaults."""
    from sase.llm_provider.registry import provider_cli_status_color_map

    return provider_cli_status_color_map()


_PROMPT_PRETTY_MAX_CHARS = 80
_PROMPT_JSON_MAX_CHARS = 200


def handle_agents_list(args: argparse.Namespace) -> None:
    """Render the running-agents list view (pretty or JSON)."""
    include_all = bool(getattr(args, "all", False))
    project_filter: str | None = getattr(args, "project", None)
    as_json = bool(getattr(args, "json", False))

    agents = agent_list_entries(include_recent=include_all, project=project_filter)

    if as_json:
        _print_json(agents)
        return

    _print_pretty(agents, include_all=include_all)


def _print_json(agents: list[AgentListEntry]) -> None:
    """Write a stable-shape JSON array to stdout."""
    payload = [_agent_to_json(a) for a in agents]
    json.dump(payload, sys.stdout, indent=2)
    sys.stdout.write("\n")


def _agent_to_json(agent: AgentListEntry) -> dict[str, object]:
    prompt = agent.prompt
    if prompt is not None and len(prompt) > _PROMPT_JSON_MAX_CHARS:
        prompt = prompt[:_PROMPT_JSON_MAX_CHARS]

    started_at_iso = agent.started_at.isoformat() if agent.started_at else None

    return {
        "name": agent.name,
        "project": agent.project,
        "pid": agent.pid,
        "model": agent.model,
        "provider": agent.provider,
        "workspace_num": agent.workspace_num,
        "status": agent.status,
        **(
            {"paused_for_reboot": True, "status_label": REBOOT_PAUSED_STATUS}
            if agent.paused_for_reboot
            else {}
        ),
        "status_bucket": agent.status_bucket,
        "duration_seconds": agent.duration_seconds,
        "started_at": started_at_iso,
        "approve": agent.approve,
        "prompt_snippet": prompt,
        "artifacts_dir": agent.artifacts_dir,
        "waiting_for": list(agent.wait.wait_for),
        "wait_for_beads": list(agent.wait.wait_for_beads),
        "wait_for_hoods": list(agent.wait.wait_for_hoods),
        "wait_for_epics_of": list(agent.wait.wait_for_epics_of),
        "epic_follows": [dict(entry) for entry in agent.wait.epic_follows],
        "queue_capacity": agent.wait.queue_capacity,
        "queue_capacity_explicit": agent.wait.queue_capacity_explicit,
        "queue_capacity_multiplier": agent.wait.queue_capacity_multiplier,
        "wait_runners": agent.wait.wait_runners,
        "wait_runners_explicit": agent.wait.wait_runners_explicit,
        "wait_priority": agent.wait.wait_priority,
        "queue_weight": agent.wait.queue_weight,
        "queue_weight_explicit": agent.wait.queue_weight_explicit,
        "queue_weight_invalid": agent.wait.queue_weight_invalid,
        "queue_weight_error": agent.wait.queue_weight_error,
        "slot_requested_at": agent.wait.slot_requested_at,
        "runner_slots_in_use": agent.wait.runner_slots_in_use,
        "runner_occupied_capacity": agent.wait.runner_occupied_capacity,
        "runner_effective_limit": agent.wait.runner_effective_limit,
        "runner_admission_limit": agent.wait.runner_admission_limit,
        "runner_slot_queue_position": agent.wait.runner_slot_queue_position,
        "runner_slot_queue_size": agent.wait.runner_slot_queue_size,
        "runner_capacity_blockers": list(agent.wait.runner_capacity_blockers),
        "held_by": agent.wait.held_by,
        "hold_expires_at": agent.wait.hold_expires_at,
        "parent_agent_name": agent.parent_agent_name,
        "agent_session": agent.agent_session,
        "agent_session_role": agent.agent_session_role,
        "agent_role": agent.agent_role,
        "role_grant": agent.role_grant,
        "tribe": agent.tribe,
        "agent_clan": agent.agent_clan,
        "agent_clan_generation": agent.agent_clan_generation,
        "clan_tribe": agent.clan_tribe,
        "runner_slot_holders": list(agent.wait.runner_slot_holders),
        "capacity_state": agent.capacity_state,
        "capacity_charged": agent.capacity_charged,
        "capacity_reason": agent.capacity_reason,
        "is_monitor": agent.is_monitor,
        "monitor_id": agent.monitor_id,
        "monitor_state": agent.monitor_state,
        "monitor_label": agent.monitor_label,
        "monitor_command": agent.monitor_command,
        "monitor_exit_code": agent.monitor_exit_code,
        "monitor_start_status": agent.monitor_start_status,
        "monitor_stop_status": agent.monitor_stop_status,
        "autonomy": _autonomy_json(agent),
    }


def _autonomy_json(agent: AgentListEntry) -> dict[str, object] | None:
    """Return the ``autonomy`` JSON block for one entry, if it has one."""
    record = agent.autonomy
    if not isinstance(record, dict) or not record:
        return None
    from sase.autonomy.record import summarize_record

    summary = summarize_record(record)
    profile_class = None
    if summary is not None:
        profile_class = summary.get("class")
    return {
        "profile": record.get("profile"),
        "class": profile_class,
        "selection": record.get("selection"),
        "overrides": record.get("overrides", {}),
        "source": record.get("source"),
        "revision": record.get("revision"),
    }


def _print_pretty(agents: list[AgentListEntry], *, include_all: bool) -> None:
    console = Console()

    title_label = "Agents" if include_all else "Running Agents"
    title = f"{title_label} ({len(agents)})"

    if not agents:
        console.print(
            Panel(
                Text.from_markup(
                    "[dim]No running agents.[/dim]\n"
                    "Start one with [bold]sase run <macro>[/bold] or"
                    " [bold]sase tui[/bold]."
                ),
                title=title,
                border_style="cyan",
            )
        )
        return

    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column("NAME", style="bold")
    table.add_column("PROJECT")
    table.add_column("WS", justify="right")
    table.add_column("MODEL")
    table.add_column("PROVIDER")
    table.add_column("DURATION", justify="right")
    table.add_column("STATUS", no_wrap=any(agent.paused_for_reboot for agent in agents))
    table.add_column("AUTO")
    table.add_column("PROMPT")

    for agent in agents:
        table.add_row(
            agent.name or "-",
            project_display_name_for(agent.project),
            _workspace_cell(agent),
            agent.model or "-",
            _provider_badge(agent.provider),
            agent.duration,
            _status_badge(agent),
            agent.autonomy_profile or "",
            _truncate_prompt(
                humanize_vcs_refs_in_text(agent.prompt) if agent.prompt else None,
                _PROMPT_PRETTY_MAX_CHARS,
            ),
        )

    console.print(Panel(table, title=title, border_style="cyan"))


def _workspace_cell(agent: AgentListEntry) -> Text | str:
    """Return the WS column, with a dim held/released hint for HIJACKED rows."""
    if agent.status != "HIJACKED":
        return "-" if agent.workspace_num is None else str(agent.workspace_num)
    held = False
    try:
        from sase.agent.hijack.custody import hijack_skips_claim_release

        held = hijack_skips_claim_release(
            artifacts_dir=agent.artifacts_dir,
            workspace_num=agent.workspace_num,
        )
    except Exception:
        held = True
    suffix = "held" if held else "released"
    if agent.workspace_num is None:
        return Text(suffix, style="dim")
    return Text(f"#{agent.workspace_num} {suffix}", style="dim")


def _status_badge(agent: AgentListEntry) -> Text:
    if agent.paused_for_reboot:
        return Text(REBOOT_PAUSED_STATUS, style="bold #FF5FAF")
    monitor = None
    if agent.monitor_start_status or agent.monitor_stop_status:
        monitor = monitor_status_pair(
            agent.monitor_start_status, agent.monitor_stop_status
        )
    return agent_status_text(
        agent.status, monitor=monitor, monitor_state=agent.monitor_state
    )


def _provider_badge(provider: str | None) -> Text:
    if not provider:
        return Text("-")
    color = _get_provider_colors().get(provider.lower(), "")
    return Text(provider, style=color) if color else Text(provider)


def _truncate_prompt(prompt: str | None, limit: int) -> str:
    if not prompt:
        return "-"
    single_line = prompt.replace("\n", " ").strip()
    if len(single_line) <= limit:
        return single_line
    return single_line[: max(limit - 1, 1)] + "…"
