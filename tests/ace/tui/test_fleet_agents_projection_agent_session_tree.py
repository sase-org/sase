from __future__ import annotations

from datetime import datetime

import pytest

from sase.ace.tui.models._fleet_agents_nodes import _remote_agent_session_container
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.fleet_agents import project_fleet_agents
from sase.ace.tui.widgets._agent_list_rendering import format_agent_option
from sase.agent.status_buckets import agent_status_bucket
from sase.core.agent_cleanup_targets import agent_cleanup_status, agent_is_dismissable
from tests.ace.tui.fleet_fixture import fleet_host_response, fleet_summary


def _remote_agent_session_summaries() -> tuple[dict[str, object], ...]:
    root = fleet_summary(
        agent_id="remote-session",
        run_id="20260910120000",
        agent_name="remote-session",
        legacy_family_id="remote-session",
        legacy_family_role="root",
    )
    code = fleet_summary(
        agent_id="remote-session--code",
        run_id="20260910120100",
        agent_name="remote-session--code",
        legacy_family_id="remote-session",
        legacy_family_role="member",
        parent_timestamp="20260910120000",
    )
    monitor = fleet_summary(
        agent_id="remote-session--mon",
        run_id="20260910120200",
        agent_name="remote-session--mon",
        legacy_family_id="remote-session",
        legacy_family_role="monitor",
        row_kind="monitor",
        parent_timestamp="20260910120000",
        occupied_runner_slot=False,
    )
    gate = fleet_summary(
        agent_id="remote-session--gate",
        run_id="20260910120300",
        agent_name="remote-session--gate",
        legacy_family_id="remote-session",
        legacy_family_role="gate",
        row_kind="gate",
        parent_timestamp="20260910120000",
        occupied_runner_slot=False,
    )
    proc = fleet_summary(
        agent_id="remote-session--proc",
        run_id="20260910120400",
        agent_name="remote-session--proc",
        legacy_family_id="remote-session",
        legacy_family_role="proc",
        row_kind="proc",
        parent_timestamp="20260910120000",
        occupied_runner_slot=False,
    )
    return root, code, monitor, gate, proc


def _tree_shape(agents: list[Agent]) -> list[tuple[object, ...]]:
    return [
        (
            agent.identity,
            agent.parent_timestamp,
            agent.is_agent_session_container_row,
            agent.is_clan_container,
            agent.is_remote_agent_session_container,
            tuple(child.identity for child in agent.followup_agents),
            agent.fleet_origin_alias,
        )
        for agent in agents
    ]


def test_project_fleet_agents_builds_a_remote_agent_session_container_with_turns() -> (
    None
):
    response = fleet_host_response(
        alias="apollo",
        summaries=_remote_agent_session_summaries(),
    )

    projection = project_fleet_agents(catalog_response=response)
    rows = list(projection.fleet_rows)
    by_name = {row.agent_name: row for row in rows}
    root = by_name["remote-session"]
    code = by_name["remote-session--code"]
    monitor = by_name["remote-session--mon"]
    gate = by_name["remote-session--gate"]
    proc = by_name["remote-session--proc"]

    assert root.is_agent_session_container_row is True
    assert root.fleet_origin_alias == "apollo"
    assert {child.agent_name for child in root.followup_agents} == {
        "remote-session--code",
        "remote-session--mon",
        "remote-session--gate",
        "remote-session--proc",
    }
    assert code.is_agent_session_member_child is True
    assert monitor.is_monitor is True
    assert gate.is_gate is True
    assert proc.is_named_proc is True
    assert all(
        child.parent_timestamp == root.raw_suffix for child in root.followup_agents
    )
    left, _, _ = format_agent_option(root, 0, is_selected=False)
    assert "[agent]" not in left.plain
    from sase.ace.tui.widgets._agent_list_helpers import compute_fold_annotation

    annotation = compute_fold_annotation(
        root,
        {root.raw_suffix: (len(root.followup_agents), 0)},
        set(),
    )
    assert annotation.startswith(" ×")


def test_project_fleet_agents_drops_container_plus_concrete_duplicates() -> None:
    concrete = fleet_summary(
        agent_id="sase-zr.1",
        run_id="run-current",
        agent_name="sase-zr.1",
        legacy_family_id="sase-zr",
        legacy_family_role="root",
        current_instance=True,
        revision=4,
    )
    container = fleet_summary(
        agent_id="sase-zr.1",
        run_id="run-container",
        agent_name="sase-zr.1",
        legacy_family_id="sase-zr",
        legacy_family_role="root",
        row_kind="container_header",
        current_instance=False,
        container_projected_concrete_agent=True,
        revision=3,
    )
    member = fleet_summary(
        agent_id="sase-zr.1--code",
        run_id="run-code",
        agent_name="sase-zr.1--code",
        legacy_family_id="sase-zr",
        legacy_family_role="member",
        parent_timestamp="run-current",
    )
    response = fleet_host_response(
        alias="apollo",
        summaries=(container, concrete, member),
    )

    projection = project_fleet_agents(catalog_response=response)
    names = [row.agent_name for row in projection.fleet_rows]
    assert names.count("sase-zr.1") == 1
    root = next(row for row in projection.fleet_rows if row.agent_name == "sase-zr.1")
    assert root.fleet_current_instance is True
    # Dual-core window: the pre-flip core passes the legacy row kind through
    # while the flipped core normalizes it to the canonical turn spelling.
    assert root.fleet_row_kind in ("agent_shell", "agent_turn")
    assert root.is_agent_session_container_row is True


def test_project_fleet_agents_drops_superseded_non_current_top_level_instances() -> (
    None
):
    current = fleet_summary(
        agent_id="solo",
        run_id="run-new",
        agent_name="solo",
        legacy_family_id=None,
        current_instance=True,
        revision=5,
    )
    stale = fleet_summary(
        agent_id="solo",
        run_id="run-old",
        agent_name="solo",
        legacy_family_id=None,
        current_instance=False,
        status="done",
        revision=2,
    )
    historical = fleet_summary(
        agent_id="solo",
        run_id="run-history",
        agent_name="solo--old",
        legacy_family_id="solo",
        legacy_family_role="historical_shell",
        row_kind="historical_shell",
        current_instance=False,
        parent_timestamp="run-new",
        status="done",
        revision=1,
    )
    response = fleet_host_response(
        alias="apollo",
        summaries=(stale, current, historical),
    )

    projection = project_fleet_agents(catalog_response=response)
    by_name = {row.agent_name: row for row in projection.fleet_rows}
    assert "solo" in by_name
    assert by_name["solo"].fleet_current_instance is True
    assert "solo--old" in by_name
    assert by_name["solo--old"].parent_timestamp == by_name["solo"].raw_suffix
    assert [row.agent_name for row in projection.fleet_rows].count("solo") == 1


def test_project_fleet_agents_nests_under_real_root_instead_of_synthesizing() -> None:
    """Owner session identity (legacy family_id) is enough to attach members when run ids differ."""
    root = fleet_summary(
        agent_id="crew",
        run_id="20260910120000",
        agent_name="crew",
        legacy_family_id="crew",
        legacy_family_role="root",
        status="TALE DONE",
        current_instance=False,
    )
    historical = fleet_summary(
        agent_id="crew--plan",
        run_id="20260910113000",
        agent_name="crew--plan",
        legacy_family_id="crew",
        legacy_family_role="historical_shell",
        row_kind="historical_shell",
        parent_timestamp="crew",
        status="TALE DONE",
        current_instance=False,
    )
    response = fleet_host_response(alias="apollo", summaries=(root, historical))

    projection = project_fleet_agents(catalog_response=response)
    rows = list(projection.fleet_rows)
    by_name = {row.agent_name: row for row in rows}
    assert "crew" in by_name
    assert by_name["crew"].is_remote_agent_session_container is False
    assert by_name["crew--plan"].parent_timestamp == by_name["crew"].raw_suffix
    assert not any(row.is_remote_agent_session_container for row in rows)


def test_project_fleet_agents_synthesizes_a_stable_root_when_page_omits_it() -> None:
    code = fleet_summary(
        agent_id="crew--code",
        run_id="20260910120100",
        agent_name="crew--code",
        legacy_family_id="crew",
        legacy_family_role="member",
        parent_timestamp="20260910120000",
    )
    monitor = fleet_summary(
        agent_id="crew--mon",
        run_id="20260910120200",
        agent_name="crew--mon",
        legacy_family_id="crew",
        legacy_family_role="monitor",
        row_kind="monitor",
        parent_timestamp="20260910120000",
        occupied_runner_slot=False,
    )
    response = fleet_host_response(alias="apollo", summaries=(code, monitor))

    first = project_fleet_agents(catalog_response=response)
    second = project_fleet_agents(catalog_response=response)
    roots = [row for row in first.fleet_rows if not row.is_agent_session_member_child]
    assert len(roots) == 1
    container = roots[0]
    assert container.is_remote_agent_session_container is True
    assert container.is_agent_session_container_row is True
    assert container.agent_session == "crew"
    assert container.raw_suffix == "fleet:apollo:session:crew"
    assert container.identity == second.fleet_rows[0].identity or any(
        row.identity == container.identity for row in second.fleet_rows
    )
    assert _tree_shape(list(first.fleet_rows)) == _tree_shape(list(second.fleet_rows))


def test_project_fleet_agents_preserves_selection_identity_across_refresh() -> None:
    response = fleet_host_response(
        alias="apollo",
        summaries=_remote_agent_session_summaries(),
    )
    first = project_fleet_agents(catalog_response=response)
    selected = next(
        row for row in first.fleet_rows if row.is_agent_session_container_row
    )
    second = project_fleet_agents(catalog_response=response)
    assert any(row.identity == selected.identity for row in second.fleet_rows)
    assert _tree_shape(list(first.fleet_rows)) == _tree_shape(list(second.fleet_rows))


def test_project_mixed_agent_tree_matches_reproject_and_refilter_shapes() -> None:
    from sase.ace.tui.actions.agents._fleet_projection import AgentFleetProjectionMixin
    from sase.ace.tui.models._agent_tree import project_mixed_agent_tree

    local = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="research.one",
        project_file="/tmp/sase.sase",
        status="RUNNING",
        start_time=datetime(2026, 7, 17, 10, 0, 0),
        raw_suffix="local-one",
        agent_name="research.one",
        agent_clan="research",
        agent_clan_generation="g1",
    )
    local_peer = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="research.two",
        project_file="/tmp/sase.sase",
        status="DONE",
        start_time=datetime(2026, 7, 17, 10, 1, 0),
        raw_suffix="local-two",
        agent_name="research.two",
        agent_clan="research",
        agent_clan_generation="g1",
    )
    remote = list(
        project_fleet_agents(
            catalog_response=fleet_host_response(
                alias="apollo",
                summaries=_remote_agent_session_summaries(),
            )
        ).fleet_rows
    )
    expected = project_mixed_agent_tree([local, local_peer], remote)
    assert any(row.is_clan_container for row in expected)
    assert any(
        row.is_agent_session_container_row and row.fleet_origin_alias == "apollo"
        for row in expected
    )

    class _Harness(AgentFleetProjectionMixin):
        def __init__(self) -> None:
            self.current_tab = "agents"
            self.current_idx = 0
            self._agents = [local]
            self._agents_with_children = [local, local_peer]
            self._agents_local_with_children = [local, local_peer]
            self._agents_fleet_rows = remote
            self._agents_refresh_active_source = "unknown"

        def _fleet_rows_with_dispatch_provisionals(
            self, rows: list[Agent]
        ) -> list[Agent]:
            return rows

        def _finalize_agent_list(self, *_args: object, **_kwargs: object) -> None:
            self._agents = list(self._agents_with_children)

        def _update_agents_header(self) -> None:
            return None

    harness = _Harness()
    harness._reproject_agents_from_current_mode(source="fleet_refresh")
    assert _tree_shape(harness._agents_with_children) == _tree_shape(expected)
    refiltered = harness._agents_source_for_current_mode(
        list(harness._agents_local_with_children)
    )
    assert _tree_shape(refiltered) == _tree_shape(expected)


def _remote_crew_container(*members: tuple[str, str, str | None]) -> Agent:
    """Project a remote session whose page omits its root row."""
    summaries = tuple(
        fleet_summary(
            agent_id=f"crew--{suffix}",
            run_id=f"2026091012{index:02d}00",
            agent_name=f"crew--{suffix}",
            legacy_family_id="crew",
            legacy_family_role="member",
            parent_timestamp="20260910120000",
        )
        for index, (suffix, _status, _bucket) in enumerate(members, start=1)
    )
    projection = project_fleet_agents(
        catalog_response=fleet_host_response(alias="apollo", summaries=summaries)
    )
    by_name = {row.agent_name: row for row in projection.fleet_rows}
    rows = []
    for suffix, status, bucket in members:
        row = by_name[f"crew--{suffix}"]
        row.status = status
        row.status_bucket = bucket
        rows.append(row)
    return _remote_agent_session_container("apollo", "crew", rows)


def test_remote_session_container_keeps_its_own_source_rule() -> None:
    gate = ("gate", "UPDATE SASE?", "Stopped")

    mixed = _remote_crew_container(gate, ("code", "RUNNING", None))
    assert mixed.is_clan_container is False
    assert mixed.status == "QUESTION"
    assert mixed.status_display_source is None

    failed = _remote_crew_container(gate, ("code", "FAILED", None))
    assert failed.status == "QUESTION"
    assert failed.status_display_source is None

    for lone in (gate, ("code", "TESTING", "Running"), ("code", "FAILED", None)):
        container = _remote_crew_container(lone, ("plan", "DONE", None))
        assert container.status == lone[1]
        assert container.status_display_source is not None
        assert container.status_display_source.agent_name == f"crew--{lone[0]}"


def test_remote_custom_gate_label_does_not_make_its_session_running() -> None:
    """A peer cannot say whether a follow-up was requested, so the label stays."""
    summaries = _remote_agent_session_summaries()
    root, gate = summaries[0], summaries[3]
    root["presentation"] = {"owner_status": True}
    root["status"] = "DONE"
    gate["presentation"] = {
        "owner_status": True,
        "agent_session_role": "gate",
        "gate_id": "g1",
        "gate_kind": "custom",
        "gate_state": "answered",
        "turn_start_status": "REPAIR?",
        "turn_stop_status": "ANSWERED",
    }

    projection = project_fleet_agents(
        catalog_response=fleet_host_response(alias="apollo", summaries=(root, gate))
    )

    by_name = {row.agent_name: row for row in projection.fleet_rows}
    for name in ("remote-session--gate", "remote-session"):
        row = by_name[name]
        assert (row.status, agent_status_bucket(row)) == ("ANSWERED", "Done"), name


@pytest.mark.parametrize("word", ["canceled", "cancelled", "CANCELED"])
def test_remote_canceled_gate_shows_on_gate_and_session(word: str) -> None:
    """The owner can still send the status that the gate would have settled on."""
    summaries = _remote_agent_session_summaries()
    root, gate = summaries[0], summaries[3]
    root["presentation"] = {"owner_status": True}
    root["status"] = "DONE"
    gate["status"] = word
    gate["presentation"] = {
        "owner_status": True,
        "agent_session_role": "gate",
        "gate_id": "g1",
        "gate_kind": "approval",
        "gate_state": "stopped",
        "turn_start_status": "PLAN",
        "turn_stop_status": "PLAN APPROVED",
    }

    projection = project_fleet_agents(
        catalog_response=fleet_host_response(alias="apollo", summaries=(root, gate))
    )

    by_name = {row.agent_name: row for row in projection.fleet_rows}
    for name in ("remote-session--gate", "remote-session"):
        row = by_name[name]
        assert (row.status, agent_status_bucket(row)) == ("CANCELED", "Done"), name


def test_remote_monitor_label_stays_on_its_session() -> None:
    """A peer cannot say whether a follow-up is coming, so nothing changes."""
    summaries = _remote_agent_session_summaries()
    root, monitor = summaries[0], summaries[2]
    root["presentation"] = {"owner_status": True}
    root["status"] = "DONE"
    monitor["status"] = "TESTED"
    monitor["presentation"] = {
        "owner_status": True,
        "agent_session_role": "monitor",
        "monitor_id": "m1",
        "monitor_state": "completed",
        "turn_start_status": "TESTING",
        "turn_stop_status": "TESTED",
    }

    projection = project_fleet_agents(
        catalog_response=fleet_host_response(alias="apollo", summaries=(root, monitor))
    )

    by_name = {row.agent_name: row for row in projection.fleet_rows}
    rows = [by_name["remote-session--mon"], by_name["remote-session"]]
    assert rows[0].is_monitor
    for row in rows:
        assert row.status == agent_cleanup_status(row) == "TESTED"
        assert not agent_is_dismissable(row)
