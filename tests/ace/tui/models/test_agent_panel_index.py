"""Tests for ``AgentPanelIndex`` — Phase 4 of tui_perf_overhaul_1."""

from __future__ import annotations

from datetime import datetime, timedelta

from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_panel_index import (
    AgentPanelIndex,
    _PanelSlice,
    build_agent_panel_index,
)
from tests._monitor_ended_session_helpers import monitor_ended_rows

_DISMISSABLE = {
    "DONE",
    "FAILED",
    "PLAN COMMITTED",
    "PLAN DONE",
    "TALE DONE",
    "EPIC CREATED",
}


def _agent(
    *,
    cl_name: str = "demo",
    project_file: str = "/repo/proj.sase",
    tribe: str | None = None,
    agent_name: str | None = None,
    status: str = "RUNNING",
    raw_suffix: str | None = "20260425143000",
    parent_timestamp: str | None = None,
    start_time: datetime | None = datetime(2026, 4, 25, 12, 0, 0),
) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=cl_name,
        project_file=project_file,
        status=status,
        start_time=start_time,
        agent_name=agent_name,
        tribe=tribe,
        raw_suffix=raw_suffix,
        parent_timestamp=parent_timestamp,
    )


def test_empty_agents_yields_empty_index() -> None:
    index = build_agent_panel_index([], dismissable_statuses=_DISMISSABLE)
    assert index.keys_per_agent == []
    assert index.panels == {}
    assert index.non_child_indices == []
    assert index.hidden_starting_indices == []
    assert index.completed_count == 0
    assert index.non_child_total == 0
    assert index.top_level_total == 0
    assert index.non_child_position(0) == 0


def test_groups_agents_into_panels_by_tribe() -> None:
    a0 = _agent(raw_suffix="A", tribe=None)
    a1 = _agent(raw_suffix="B", tribe="alpha")
    a2 = _agent(raw_suffix="C", tribe="alpha")
    a3 = _agent(raw_suffix="D", tribe="beta")
    index = build_agent_panel_index([a0, a1, a2, a3], dismissable_statuses=_DISMISSABLE)

    assert index.keys_per_agent == [None, "alpha", "alpha", "beta"]
    assert set(index.panels.keys()) == {None, "alpha", "beta"}
    no_tribe = index.slice_for(None)
    assert no_tribe.agents == [a0]
    assert no_tribe.global_indices == [0]
    assert no_tribe.global_to_local == {0: 0}

    alpha = index.slice_for("alpha")
    assert alpha.agents == [a1, a2]
    assert alpha.global_indices == [1, 2]
    assert alpha.global_to_local == {1: 0, 2: 1}


def test_starting_agents_keep_keys_but_are_hidden_from_panel_slices() -> None:
    a0 = _agent(raw_suffix="A", tribe=None, status="STARTING")
    a1 = _agent(raw_suffix="B", tribe="alpha")
    a2 = _agent(raw_suffix="C", tribe="alpha", status="STARTING")
    a3 = _agent(raw_suffix="D", tribe="beta")
    index = build_agent_panel_index(
        [a0, a1, a2, a3],
        dismissable_statuses=_DISMISSABLE,
    )

    assert index.keys_per_agent == [None, "alpha", "alpha", "beta"]
    assert index.hidden_starting_indices == [0, 2]
    assert set(index.panels.keys()) == {"alpha", "beta"}
    assert index.slice_for("alpha").agents == [a1]
    assert index.slice_for("alpha").global_indices == [1]
    assert index.slice_for("alpha").global_to_local == {1: 0}
    assert index.slice_for("beta").global_indices == [3]
    assert index.non_child_indices == [1, 3]
    assert index.non_child_total == 2


def test_top_level_total_includes_hidden_starting_but_not_children() -> None:
    """The inclusive top-level total counts hidden STARTING rows.

    ``non_child_total`` excludes hidden STARTING rows because they are not
    rendered/selectable, while ``top_level_total`` adds them back in for the
    info-panel headline. Workflow children — starting or not — are never
    counted in either total.
    """
    parent = _agent(raw_suffix="parent")
    starting = _agent(raw_suffix="starting", status="STARTING")
    child = _agent(raw_suffix=None, parent_timestamp="parent")
    starting_child = _agent(
        raw_suffix=None, status="STARTING", parent_timestamp="parent"
    )
    agents = [parent, starting, child, starting_child]
    index = build_agent_panel_index(agents, dismissable_statuses=_DISMISSABLE)

    assert index.non_child_indices == [0]
    assert index.hidden_starting_indices == [1]
    assert index.non_child_total == 1
    assert index.top_level_total == 2


def test_top_level_total_matches_non_child_total_without_starting() -> None:
    """With no hidden STARTING rows the inclusive total equals the rendered one."""
    agents = [_agent(raw_suffix="a"), _agent(raw_suffix="b", tribe="alpha")]
    index = build_agent_panel_index(agents, dismissable_statuses=_DISMISSABLE)
    assert index.hidden_starting_indices == []
    assert index.top_level_total == index.non_child_total == 2


def test_merged_index_places_every_agent_in_single_panel() -> None:
    a0 = _agent(raw_suffix="A", tribe=None)
    a1 = _agent(raw_suffix="B", tribe="alpha")
    a2 = _agent(raw_suffix="C", tribe="beta")

    index = build_agent_panel_index(
        [a0, a1, a2],
        dismissable_statuses=_DISMISSABLE,
        merge_tribe_panels=True,
    )

    assert index.keys_per_agent == [None, None, None]
    assert set(index.panels.keys()) == {None}
    merged = index.slice_for(None)
    assert merged.agents == [a0, a1, a2]
    assert merged.global_indices == [0, 1, 2]
    assert merged.global_to_local == {0: 0, 1: 1, 2: 2}


def test_local_idx_for_returns_minus_one_for_other_panels() -> None:
    a0 = _agent(raw_suffix="A", tribe=None)
    a1 = _agent(raw_suffix="B", tribe="alpha")
    index = build_agent_panel_index([a0, a1], dismissable_statuses=_DISMISSABLE)
    assert index.local_idx_for("alpha", 0) == -1
    assert index.local_idx_for(None, 1) == -1
    assert index.local_idx_for("missing", 0) == -1


def test_completed_count_counts_dismissable_statuses_only() -> None:
    agents = [
        _agent(raw_suffix="a", status="RUNNING"),
        _agent(raw_suffix="b", status="DONE"),
        _agent(raw_suffix="c", status="FAILED"),
        _agent(raw_suffix="d", status="WAIT"),
    ]
    index = build_agent_panel_index(agents, dismissable_statuses=_DISMISSABLE)
    assert index.completed_count == 2


def test_completed_count_reads_a_settled_monitor_by_state_once() -> None:
    root, monitor = monitor_ended_rows(state="failed", clan="crew")
    running, _ = monitor_ended_rows("beta", monitor_followup_outcome="launched")
    clan = project_clan_tree([monitor])[0]
    assert clan.is_clan_container and clan.runtime_children == [monitor]
    assert root.status == monitor.status == "TESTED"

    index = build_agent_panel_index(
        [clan, root, monitor, running], dismissable_statuses=_DISMISSABLE
    )

    assert index.completed_count == 2


def test_non_child_indices_excludes_workflow_children() -> None:
    parent = _agent(raw_suffix="parent")
    child = _agent(raw_suffix=None, parent_timestamp="parent")
    extra = _agent(raw_suffix="x")
    agents = [parent, child, extra]
    index = build_agent_panel_index(agents, dismissable_statuses=_DISMISSABLE)
    assert index.non_child_indices == [0, 2]
    assert index.non_child_total == 2
    # Position is 1-based via bisect_right semantics.
    assert index.non_child_position(0) == 1
    assert index.non_child_position(1) == 1  # child shares parent's position
    assert index.non_child_position(2) == 2


def test_slice_for_unknown_key_returns_empty_slice() -> None:
    index = AgentPanelIndex()
    empty = index.slice_for("missing")
    assert isinstance(empty, _PanelSlice)
    assert empty.agents == []
    assert empty.global_indices == []
    assert empty.global_to_local == {}


def test_starting_rows_stay_hidden_at_every_age() -> None:
    """A STARTING row is always hidden, regardless of ``start_time`` age.

    Regression test for a count-only contract violation: a claim row whose
    artifacts dir never resolves used to age out of hiding and reappear as a
    normal, selectable row — reintroducing the phantom node the ``<N>
    starting`` headline count exists to replace. Status is the only signal;
    age, a missing ``start_time``, and a ``start_time`` in the future must
    never expose the row.
    """
    now = datetime(2026, 4, 25, 12, 0, 30)
    recent = _agent(raw_suffix="recent", status="STARTING", start_time=now)
    boundary = _agent(
        raw_suffix="boundary",
        status="STARTING",
        start_time=now - timedelta(seconds=120),
    )
    stale = _agent(
        raw_suffix="stale", status="STARTING", start_time=now - timedelta(hours=6)
    )
    missing_time = _agent(raw_suffix="missing", status="STARTING", start_time=None)
    future = _agent(
        raw_suffix="future", status="STARTING", start_time=now + timedelta(hours=1)
    )
    agents = [recent, boundary, stale, missing_time, future]

    index = build_agent_panel_index(agents, dismissable_statuses=_DISMISSABLE)

    assert index.hidden_starting_indices == [0, 1, 2, 3, 4]
    assert index.non_child_indices == []
    assert index.panels == {}
    assert index.top_level_total == 5


def test_non_starting_rows_render_regardless_of_start_time_age() -> None:
    """Non-STARTING controls stay selectable with old or missing timestamps."""
    now = datetime(2026, 4, 25, 12, 0, 30)
    old_running = _agent(
        raw_suffix="old", status="RUNNING", start_time=now - timedelta(hours=6)
    )
    no_start_time = _agent(raw_suffix="no-start", status="WAIT", start_time=None)
    agents = [old_running, no_start_time]

    index = build_agent_panel_index(agents, dismissable_statuses=_DISMISSABLE)

    assert index.hidden_starting_indices == []
    assert index.non_child_indices == [0, 1]
    assert index.top_level_total == 2
