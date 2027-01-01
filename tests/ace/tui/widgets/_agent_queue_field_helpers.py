"""Shared helpers for the split deck-header ``Queue:`` field tests.

Helpers that more than one ``test_agent_queue_field*`` module needs live here
under public names.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.widgets.prompt_panel._agent_queue_field import build_queue_section
from tests.ace.tui.models._agent_tree_clan_status_helpers import make_base_agent
from tests.ace.tui.widgets._agent_display_helpers import make_agent

QUEUE_NOW = datetime(2026, 7, 25, 8, 5)
QUEUE_REQUESTED = "2026-07-25T12:00:00Z"
QUEUE_SHORT = ({"code": "insufficient-capacity", "message": "Insufficient."},)

QUEUE_SETTINGS: dict[str, object] = {
    "queue_weight": 4.0,
    "queue_weight_explicit": True,
    "queue_capacity": 16,
    "queue_capacity_explicit": True,
}


@pytest.fixture(autouse=True)
def pin_queue_clock(monkeypatch: pytest.MonkeyPatch, tz_divergence: None) -> None:
    for module in ("_agent_queue_field", "_agent_queue_section"):
        monkeypatch.setattr(
            f"sase.ace.tui.widgets.prompt_panel.{module}.local_now", lambda: QUEUE_NOW
        )


def queue_field(agent: Agent) -> str:
    """Return the field without its label, one row per line."""
    section = build_queue_section(agent)
    return "" if section is None else "\n".join(line.plain for line in section.lines)


def queue_waiter(**overrides: object) -> Agent:
    values: dict[str, object] = {
        "status": "QUEUED",
        "agent_name": "waiter",
        "queue_weight": 4.0,
        "queue_weight_explicit": True,
        "queue_capacity": 16,
        "queue_capacity_explicit": True,
        "slot_requested_at": QUEUE_REQUESTED,
        "runner_occupied_capacity": 23.0,
        "runner_effective_limit": 32.0,
        "runner_admission_limit": 16.0,
        "runner_slot_queue_position": 5,
        "runner_slot_queue_size": 5,
        "runner_capacity_blockers": QUEUE_SHORT,
        "runner_capacity_shortfall": 11.0,
        "runner_eligible": False,
    }
    values.update(overrides)
    return make_agent(**values)


def charged_agent(state: str | None, **overrides: object) -> Agent:
    values: dict[str, object] = {
        "agent_name": "worker",
        "runner_effective_limit": 32.0,
        "capacity_state": state,
        "capacity_accounting_available": True,
    }
    values.update(overrides)
    return make_agent(**values)


def scaled_waiter(multiplier: float = 0.75, **overrides: object) -> Agent:
    """Return a queued agent whose limit is a share of 32 units."""
    values: dict[str, object] = {
        "queue_capacity": None,
        "queue_capacity_multiplier": multiplier,
        "runner_occupied_capacity": 29.0,
        "runner_admission_limit": 24.0,
        "runner_capacity_shortfall": 9.0,
    }
    values.update(overrides)
    return queue_waiter(**values)


def queue_clan(*members: Agent) -> Agent:
    container = project_clan_tree(list(members))[0]
    assert container.is_clan_container
    container.runner_effective_limit = 32.0
    return container


def clan_member(name: str, status: str = "RUNNING", **fields: object) -> Agent:
    member = make_base_agent(f"research.{name}", name, status=status)
    for field, value in fields.items():
        setattr(member, field, value)
    return member
