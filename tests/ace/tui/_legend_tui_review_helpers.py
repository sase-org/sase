"""Shared helpers for Legend Plan Tier TUI review and pane tests."""

from __future__ import annotations

import io

from rich.console import Console

from sase.notifications import Notification


def render_plain(renderable: object, *, width: int = 100) -> str:
    console = Console(file=io.StringIO(), width=width, record=True)
    console.print(renderable)
    return console.export_text()


def legend_notification(
    plan_file: str,
    *,
    request_id: str = "legend-req-1",
    action_data: dict[str, str] | None = None,
) -> Notification:
    data: dict[str, str] = {
        "request_id": request_id,
        "plan_tier": "legend",
        "plan_phase_count": "3",
        "plan_epic_phase_count": "2",
        "plan_wave_count": "3",
        "plan_research": "research:202612/program_research.md",
        "agent_name": "planner",
        "original_plan_file": plan_file,
    }
    if action_data:
        data.update(action_data)
    return Notification(
        id="notif-legend-1",
        timestamp="2026-12-18T12:00:00-05:00",
        sender="plan",
        notes=["Legend plan ready"],
        files=[plan_file],
        action="EpicApproval",
        action_data=data,
    )
