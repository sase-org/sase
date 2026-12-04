"""Lane-entry tests for sequential agent sessions.

Running-monitor, lone-monitor, and failed-turn row selectors.
"""

from __future__ import annotations

from sase.agent.status_buckets import agent_status_bucket
from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent_session_members import (
    agent_session_failed_turn_row,
    agent_session_lone_running_monitor_row,
    agent_session_running_monitor_row,
)
from sase.monitor_state import MONITOR_HELD_STATE
from tests.ace.tui.models._agent_session_members_helpers import (
    make_agent,
    make_monitor_member,
)

__all__ = [
    "test_running_monitor_row_returns_nested_running_monitor",
    "test_running_monitor_row_returns_none_for_agent_turn",
    "test_running_monitor_row_returns_none_for_settled_monitor",
    "test_running_monitor_row_returns_none_for_non_session_row",
    "test_running_monitor_row_returns_none_for_clan_container",
    "test_lone_running_monitor_row_returns_monitor_when_first_turn_is_done",
    "test_lone_running_monitor_row_returns_none_for_running_agent_turn",
    "test_lone_running_monitor_row_returns_none_for_settled_monitor",
    "test_lone_running_monitor_row_returns_none_for_held_monitor",
    "test_lone_running_monitor_row_returns_none_when_agent_turn_still_in_flight",
    "test_lone_running_monitor_row_returns_none_for_non_session_row",
    "test_lone_running_monitor_row_returns_none_for_clan_container",
    "test_failed_turn_row_returns_last_failed_agent_turn",
    "test_failed_turn_row_returns_agent_turn_with_newer_held_monitor",
    "test_failed_turn_row_skips_retried_turn",
    "test_failed_turn_row_returns_none_when_bucket_not_failed",
    "test_failed_turn_row_returns_none_when_turn_in_flight",
    "test_failed_turn_row_returns_none_when_only_container_failed",
    "test_failed_turn_row_returns_none_for_clan_and_non_session",
]


def test_running_monitor_row_returns_nested_running_monitor() -> None:
    root = make_agent("alpha--0", role="root", status="DONE", stop_offset=1)
    coder = make_agent(
        "alpha--code",
        role="code",
        parent_timestamp=root.raw_suffix,
        status="DONE",
        start_offset=2,
        stop_offset=3,
    )
    monitor = make_monitor_member(
        "alpha--mon",
        root=coder,
        monitor_id="m-running",
        monitor_state="running",
    )
    root.runtime_children = [coder]
    root.followup_agents = [coder]
    coder.runtime_children = [monitor]
    coder.followup_agents = [monitor]

    assert agent_session_running_monitor_row(root) is monitor


def test_running_monitor_row_returns_none_for_agent_turn() -> None:
    root = make_agent("alpha--0", role="root", status="RUNNING")
    waiting_child = make_agent(
        "alpha--review",
        role="review",
        parent_timestamp=root.raw_suffix,
        status="WAITING",
        start_offset=1,
    )
    root.followup_agents = [waiting_child]

    assert agent_session_running_monitor_row(root) is None


def test_running_monitor_row_returns_none_for_settled_monitor() -> None:
    root = make_agent("alpha--0", role="root", status="DONE", stop_offset=1)
    coder = make_agent(
        "alpha--code",
        role="code",
        parent_timestamp=root.raw_suffix,
        status="DONE",
        start_offset=2,
        stop_offset=3,
    )
    monitor = make_monitor_member(
        "alpha--mon",
        root=coder,
        monitor_id="m-settled",
        monitor_state="completed",
        stop_offset=4,
    )
    root.runtime_children = [coder]
    root.followup_agents = [coder]
    coder.runtime_children = [monitor]
    coder.followup_agents = [monitor]

    assert agent_session_running_monitor_row(root) is None


def test_running_monitor_row_returns_none_for_non_session_row() -> None:
    agent = make_agent("solo", role="code", status="RUNNING")
    agent.agent_session = None

    assert agent_session_running_monitor_row(agent) is None


def test_running_monitor_row_returns_none_for_clan_container() -> None:
    member = make_agent("bench.1", role="code", status="DONE", stop_offset=1)
    member.agent_clan = "bench"
    member.agent_clan_generation = "gen-1"
    clan = project_clan_tree([member])[0]

    assert clan.is_clan_container is True
    assert agent_session_running_monitor_row(clan) is None


def _session_with_monitor(
    *,
    root_status: str = "DONE",
    root_stop_offset: int | None = 1,
    monitor_state: str = "running",
    monitor_stop_offset: int | None = None,
    extra_in_flight: bool = False,
) -> tuple[object, object]:
    root = make_agent(
        "alpha--0",
        role="root",
        status=root_status,
        stop_offset=root_stop_offset,
    )
    monitor = make_monitor_member(
        "alpha--mon",
        root=root,
        monitor_id="m-lone",
        monitor_state=monitor_state,
        stop_offset=monitor_stop_offset,
    )
    children = [monitor]
    if extra_in_flight:
        coder = make_agent(
            "alpha--code",
            role="code",
            parent_timestamp=root.raw_suffix,
            status="RUNNING",
            start_offset=2,
        )
        children = [coder, monitor]
        coder.runtime_children = [monitor]
        coder.followup_agents = [monitor]
    root.runtime_children = children
    root.followup_agents = children
    return root, monitor


def test_lone_running_monitor_row_returns_monitor_when_first_turn_is_done() -> None:
    root, monitor = _session_with_monitor()

    assert agent_session_lone_running_monitor_row(root) is monitor


def test_lone_running_monitor_row_returns_none_for_running_agent_turn() -> None:
    root = make_agent("alpha--0", role="root", status="RUNNING")
    waiting_child = make_agent(
        "alpha--review",
        role="review",
        parent_timestamp=root.raw_suffix,
        status="WAITING",
        start_offset=1,
    )
    root.followup_agents = [waiting_child]

    assert agent_session_lone_running_monitor_row(root) is None


def test_lone_running_monitor_row_returns_none_for_settled_monitor() -> None:
    root, _monitor = _session_with_monitor(
        monitor_state="completed",
        monitor_stop_offset=2,
    )

    assert agent_session_lone_running_monitor_row(root) is None


def test_lone_running_monitor_row_returns_none_for_held_monitor() -> None:
    root, _monitor = _session_with_monitor(monitor_state=MONITOR_HELD_STATE)

    assert agent_session_lone_running_monitor_row(root) is None


def test_lone_running_monitor_row_returns_none_when_agent_turn_still_in_flight() -> (
    None
):
    root, _monitor = _session_with_monitor(
        root_status="RUNNING",
        root_stop_offset=None,
        extra_in_flight=True,
    )

    assert agent_session_lone_running_monitor_row(root) is None


def test_lone_running_monitor_row_returns_none_for_non_session_row() -> None:
    agent = make_agent("solo", role="code", status="RUNNING")
    agent.agent_session = None

    assert agent_session_lone_running_monitor_row(agent) is None


def test_lone_running_monitor_row_returns_none_for_clan_container() -> None:
    member = make_agent("bench.1", role="code", status="DONE", stop_offset=1)
    member.agent_clan = "bench"
    member.agent_clan_generation = "gen-1"
    clan = project_clan_tree([member])[0]

    assert clan.is_clan_container is True
    assert agent_session_lone_running_monitor_row(clan) is None


def _failed_session_with_code_turn() -> tuple[object, object]:
    root = make_agent("alpha--0", role="root", status="FAILED", stop_offset=3)
    first = make_agent(
        "alpha--plan",
        role="plan",
        parent_timestamp=root.raw_suffix,
        status="DONE",
        start_offset=1,
        stop_offset=2,
    )
    code = make_agent(
        "alpha--code",
        role="code",
        parent_timestamp=root.raw_suffix,
        status="FAILED",
        start_offset=2,
        stop_offset=3,
    )
    root.runtime_children = [first, code]
    root.followup_agents = [first, code]
    return root, code


def test_failed_turn_row_returns_last_failed_agent_turn() -> None:
    root, code = _failed_session_with_code_turn()

    assert agent_session_failed_turn_row(root) is code


def test_failed_turn_row_returns_agent_turn_with_newer_held_monitor() -> None:
    root, code = _failed_session_with_code_turn()
    held = make_monitor_member(
        "alpha--held",
        root=code,
        monitor_id="m-held",
        monitor_state=MONITOR_HELD_STATE,
    )
    code.runtime_children = [held]
    code.followup_agents = [held]

    assert agent_session_failed_turn_row(root) is code


def test_failed_turn_row_skips_retried_turn() -> None:
    root, code = _failed_session_with_code_turn()
    code.retried_as_timestamp = "20260719090100"

    assert agent_session_failed_turn_row(root) is None


def test_failed_turn_row_returns_none_when_bucket_not_failed() -> None:
    root = make_agent("alpha--0", role="root", status="DONE", stop_offset=3)
    code = make_agent(
        "alpha--code",
        role="code",
        parent_timestamp=root.raw_suffix,
        status="FAILED",
        start_offset=1,
        stop_offset=2,
    )
    root.runtime_children = [code]
    root.followup_agents = [code]

    assert agent_status_bucket(root) != "Failed"
    assert agent_session_failed_turn_row(root) is None


def test_failed_turn_row_returns_none_when_turn_in_flight() -> None:
    root = make_agent("alpha--0", role="root", status="FAILED")
    running = make_agent(
        "alpha--code",
        role="code",
        parent_timestamp=root.raw_suffix,
        status="RUNNING",
        start_offset=1,
    )
    root.runtime_children = [running]
    root.followup_agents = [running]

    assert agent_session_failed_turn_row(root) is None


def test_failed_turn_row_returns_none_when_only_container_failed() -> None:
    root = make_agent("alpha--0", role="root", status="FAILED", stop_offset=2)
    done = make_agent(
        "alpha--code",
        role="code",
        parent_timestamp=root.raw_suffix,
        status="DONE",
        start_offset=1,
        stop_offset=2,
    )
    root.runtime_children = [done]
    root.followup_agents = [done]

    assert agent_session_failed_turn_row(root) is None


def test_failed_turn_row_returns_none_for_clan_and_non_session() -> None:
    member = make_agent("bench.1", role="code", status="DONE", stop_offset=1)
    member.agent_clan = "bench"
    member.agent_clan_generation = "gen-1"
    clan = project_clan_tree([member])[0]

    assert clan.is_clan_container is True
    assert agent_session_failed_turn_row(clan) is None

    solo = make_agent("solo", role="code", status="FAILED")
    solo.agent_session = None

    assert agent_session_failed_turn_row(solo) is None
