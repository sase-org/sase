"""Clan-tree grouping refresh paths for finalized Agents-tab display diffs."""

from __future__ import annotations

from typing import Any

from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent

from ._agent_display_diff_helpers import (
    _DisplayDiffApp,
    _agent,
    _display_costs,
)
from tests.ace.tui.widgets._agent_render_cache_helpers import style_at


def _clan_projection(status: str) -> list[Agent]:
    member = _agent("research.member", tribe=None, suffix="member", status=status)
    member.agent_clan = "research"
    member.agent_clan_generation = "20260718120000"
    return project_clan_tree([member])


def _layered_clan_projection(first_status: str, second_status: str) -> list[Agent]:
    first = _agent("research.first", tribe=None, suffix="first", status=first_status)
    first.agent_clan = "research"
    first.agent_clan_generation = "20260718120000"
    second = _agent(
        "research.second", tribe=None, suffix="second", status=second_status
    )
    second.agent_clan = "research"
    second.agent_clan_generation = "20260718120000"
    second.waiting_for = ["research.first"]
    return project_clan_tree([first, second])


def test_standard_clan_status_bucket_change_rebuilds_instead_of_patching(
    monkeypatch: Any,
) -> None:
    previous_agents = _clan_projection("RUNNING")
    next_agents = _clan_projection("DONE")
    app = _DisplayDiffApp(previous_agents, monkeypatch)
    app._agents_refresh_trace_records.clear()

    app._agents = next_agents
    app._refresh_agents_display_after_finalize(
        previous_agents=previous_agents,
        defer_detail=True,
    )

    assert app.full_rebuilds == 1
    assert any(
        record.fallback_reason == "clan_member_order_change"
        for record in app._agents_refresh_trace_records
    )
    assert "display_full_rebuild" in _display_costs(app)


def test_standard_clan_badge_only_change_patches_in_place(monkeypatch: Any) -> None:
    projected = _clan_projection("RUNNING")
    app = _DisplayDiffApp(projected, monkeypatch)
    app._agents_refresh_trace_records.clear()
    member = projected[1]

    member.live_file_change_hint = True

    assert app._try_patch_agent_row(member) is True
    assert app.full_rebuilds == 0
    assert app._agents_refresh_trace_records[-1].fallback_reason is None
    assert "row_patch" in _display_costs(app)


def test_layered_clan_status_change_patches_and_dims_finished_wave(
    monkeypatch: Any,
) -> None:
    previous_agents = _layered_clan_projection("RUNNING", "WAITING")
    next_agents = _layered_clan_projection("DONE", "WAITING")
    app = _DisplayDiffApp(previous_agents, monkeypatch)
    app._agents_refresh_trace_records.clear()

    app._agents = next_agents
    app._refresh_agents_display_after_finalize(
        previous_agents=previous_agents,
        defer_detail=True,
    )

    assert app.full_rebuilds == 0
    assert not any(
        record.fallback_reason == "clan_member_order_change"
        for record in app._agents_refresh_trace_records
    )
    assert "row_patch" in _display_costs(app)

    first = next(agent for agent in next_agents if agent.agent_name == "research.first")
    widget = app._widgets["#agent-list-panel"]
    agent_idx = next(
        index
        for index, agent in enumerate(widget._agents)
        if agent.identity == first.identity
    )
    row_idx = widget._row_by_agent_idx[agent_idx]
    prompt = widget.get_option_at_index(row_idx).prompt
    assert prompt is not None
    assert str(style_at(prompt, prompt.plain.index("1"))) == "dim #5FAFFF"


def test_mixed_local_fleet_wave_completion_repaints_label_without_rebuild(
    monkeypatch: Any,
) -> None:
    from sase.ace.tui.actions.agents._display_diff import build_agent_display_diff

    fleet = _agent("research.fleet", tribe=None, suffix="fleet", status="DONE")
    fleet.agent_clan = "research"
    fleet.agent_clan_generation = "20260718120000"
    fleet.fleet_origin_alias = "apollo"
    local = _agent("research.local", tribe=None, suffix="local", status="RUNNING")
    local.agent_clan = "research"
    local.agent_clan_generation = "20260718120000"
    waiter = _agent("research.waiter", tribe=None, suffix="waiter", status="WAITING")
    waiter.agent_clan = "research"
    waiter.agent_clan_generation = "20260718120000"
    waiter.waiting_for = ["research.local"]

    previous_agents = project_clan_tree([fleet, local, waiter])
    prev_fleet = next(
        agent for agent in previous_agents if agent.agent_name == "research.fleet"
    )
    assert prev_fleet.clan_wave_slot is not None
    assert prev_fleet.clan_wave_slot.open is True

    local.status = "DONE"
    next_agents = project_clan_tree([fleet, local, waiter])
    next_fleet = next(
        agent for agent in next_agents if agent.agent_name == "research.fleet"
    )

    assert next_fleet is not prev_fleet
    assert prev_fleet.clan_wave_slot is not None
    assert prev_fleet.clan_wave_slot.open is True
    assert next_fleet.clan_wave_slot is not None
    assert next_fleet.clan_wave_slot.open is False

    diff = build_agent_display_diff(previous_agents, next_agents)
    assert not diff.has_collection_changes
    assert diff.changed_same_position

    app = _DisplayDiffApp(previous_agents, monkeypatch)
    app._agents_refresh_trace_records.clear()
    app._agents = next_agents
    app._refresh_agents_display_after_finalize(
        previous_agents=previous_agents,
        defer_detail=True,
    )

    assert app.full_rebuilds == 0
    assert not any(
        record.fallback_reason == "clan_member_order_change"
        for record in app._agents_refresh_trace_records
    )
    assert "row_patch" in _display_costs(app)
