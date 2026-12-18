"""Read-only report over the durable escalation incident ledger."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone, UTC
import json
import re
import statistics
from typing import Any

from rich.console import Console
from rich.table import Table

from sase.agent.escalation_ledger import (
    list_duplicate_launch_replays,
    list_incidents,
)

_TRIGGERS = ("question", "tale_plan", "epic_plan", "legend_plan", "strand", "voluntary")
_DURATION = re.compile(r"^(\d+(?:\.\d+)?)([smhdw]?)$")
_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}


def handle_agent_escalation(args: argparse.Namespace) -> int:
    """Dispatch ``sase agent escalation list`` (also the bare default)."""
    if getattr(args, "agent_escalation_subcommand", None) not in (None, "list"):
        print("Usage: sase agent escalation {list}")
        return 2
    try:
        seconds = _parse_duration(getattr(args, "since", "30d"))
        report = _build_escalation_report(
            list_incidents(),
            list_duplicate_launch_replays(),
            since=datetime.now(UTC) - timedelta(seconds=seconds),
            since_label=getattr(args, "since", "30d"),
        )
    except ValueError as exc:
        Console(stderr=True).print(f"sase agent escalation list: {exc}", style="red")
        return 2
    except Exception as exc:  # noqa: BLE001 - report errors belong to this command.
        Console(stderr=True).print(
            f"sase agent escalation list: cannot read ledger: {exc}", style="red"
        )
        return 1
    if getattr(args, "json", False):
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        _render_escalation_report(report)
    return 0


def _parse_duration(value: object) -> float:
    match = _DURATION.fullmatch(str(value or "").strip())
    if match is None:
        raise ValueError("invalid --since; use seconds or 90s / 45m / 2h / 7d / 2w")
    seconds = float(match.group(1)) * _UNITS[match.group(2)]
    if seconds <= 0:
        raise ValueError("--since must be greater than zero")
    return seconds


def _parse_time(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _counts(
    incidents: list[dict[str, Any]], replays: list[dict[str, Any]]
) -> dict[str, Any]:
    fail_open_reasons = Counter(
        str(item.get("reason") or "unspecified")
        for item in incidents
        if item.get("state") == "fail_open"
    )
    forwarded_categories = Counter(
        str(item.get("category") or "unspecified")
        for item in incidents
        if item.get("state") == "forwarded"
    )
    useful_durations: list[float] = []
    for item in incidents:
        if item.get("state") not in {
            "forwarded",
            "failed",
            "cancelled",
            "fail_open",
        }:
            continue
        created = _parse_time(item.get("created_at"))
        updated = _parse_time(item.get("updated_at"))
        if created is not None and updated is not None:
            useful_durations.append(max(0.0, (updated - created).total_seconds()))
    states = Counter(str(item.get("state") or "unknown") for item in incidents)
    return {
        "eligible_incidents": len(incidents),
        "escalated": sum(item.get("state") != "fail_open" for item in incidents),
        "fail_open_by_reason": dict(sorted(fail_open_reasons.items())),
        "resolved": states["resolved"],
        "forwarded_by_category": dict(sorted(forwarded_categories.items())),
        "failed": states["failed"],
        "cancelled": states["cancelled"],
        "provider_switches": sum(
            bool(item.get("provider_switched")) for item in incidents
        ),
        "median_seconds_to_useful_human_notification": (
            statistics.median(useful_durations) if useful_durations else None
        ),
        "duplicate_launches_prevented": len(replays),
    }


def _build_escalation_report(
    incidents: list[dict[str, Any]],
    duplicate_launch_replays: list[dict[str, Any]],
    *,
    since: datetime,
    since_label: str,
) -> dict[str, Any]:
    """Build a stable report for incidents created inside one rolling window."""
    scoped = []
    for item in incidents:
        if item.get("trigger") not in _TRIGGERS:
            continue
        created = _parse_time(item.get("created_at"))
        if created is None or created >= since:
            scoped.append(item)
    replay_rows = [
        item
        for item in duplicate_launch_replays
        if (parsed := _parse_time(item.get("at"))) is None or parsed >= since
    ]
    totals = _counts(scoped, replay_rows)
    by_trigger: dict[str, Any] = {}
    for trigger in _TRIGGERS:
        rows = [item for item in scoped if item.get("trigger") == trigger]
        replays = [item for item in replay_rows if item.get("trigger") == trigger]
        if rows or replays:
            by_trigger[trigger] = _counts(rows, replays)
    return {
        "schema_version": 1,
        "window": {"since": since.isoformat(), "duration": since_label},
        "totals": totals,
        "triggers": by_trigger,
    }


def _fmt_duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    if seconds < 60:
        return f"{seconds:.0f}s"
    if seconds < 3600:
        return f"{seconds / 60:.1f}m"
    if seconds < 86400:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86400:.1f}d"


def _render_escalation_report(report: dict[str, Any]) -> None:
    """Render trigger outcomes with readable status colors."""
    console = Console()
    console.print(
        f"Escalation outcomes · last {report['window']['duration']}", style="bold"
    )
    table = Table(show_header=True, header_style="bold cyan")
    for column in (
        "Trigger",
        "Eligible",
        "Escalated",
        "Fail-open",
        "Resolved",
        "Forwarded",
        "Failed",
        "Cancelled",
        "Switches",
        "Median notice",
        "Dup launches stopped",
    ):
        table.add_column(column, justify="right" if column != "Trigger" else "left")
    for trigger, counts in report["triggers"].items():
        forwarded = sum(counts["forwarded_by_category"].values())
        fail_open = sum(counts["fail_open_by_reason"].values())
        table.add_row(
            trigger,
            str(counts["eligible_incidents"]),
            str(counts["escalated"]),
            str(fail_open),
            str(counts["resolved"]),
            str(forwarded),
            str(counts["failed"]),
            str(counts["cancelled"]),
            str(counts["provider_switches"]),
            _fmt_duration(counts["median_seconds_to_useful_human_notification"]),
            str(counts["duplicate_launches_prevented"]),
        )
    console.print(table)
    totals = report["totals"]
    console.print(
        "Fail-open reasons: "
        + (
            ", ".join(
                f"{key}={value}" for key, value in totals["fail_open_by_reason"].items()
            )
            or "none"
        ),
        style="yellow",
    )
    console.print(
        "Forward categories: "
        + (
            ", ".join(
                f"{key}={value}"
                for key, value in totals["forwarded_by_category"].items()
            )
            or "none"
        ),
        style="cyan",
    )


__all__ = [
    "handle_agent_escalation",
]
