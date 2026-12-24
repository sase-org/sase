"""Tribe-panel summary status rollups for failed, monitored, and hijacked agents."""

from __future__ import annotations

import pytest

from sase.ace.tui.agent_completion import collect_agent_wait_status_maps
from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_tribe_summary import build_agent_tribe_summary_snapshot
from sase.agent.status_buckets import agent_status_bucket

from ._agent_tribe_summary_helpers import NOW, make_agent


def _settled_failed_monitor(name: str, root, *, start_minute: int):
    monitor = make_agent(
        name,
        "TESTED",
        start_minute=start_minute,
        clan="research",
        generation="gen-1",
        agent_session="build",
        role="monitor",
        parent=root.raw_suffix,
    )
    monitor.status_bucket = "Failed"
    monitor.monitor_id = f"m-{name}"
    monitor.monitor_state = "failed"
    monitor.monitor_followup_outcome = "launched"
    monitor.stop_time = NOW
    return monitor


def test_settled_failed_monitor_with_followup_does_not_fail_tribe() -> None:
    from sase.ace.tui.models._agent_status_apply import (
        apply_status_overrides as _apply_status_overrides,
    )

    root = make_agent(
        "build--plan",
        "DONE",
        start_minute=0,
        clan="research",
        generation="gen-1",
        agent_session="build",
        role="plan",
    )
    starter = make_agent(
        "build--0",
        "DONE",
        start_minute=1,
        clan="research",
        generation="gen-1",
        agent_session="build",
        role="code",
        parent=root.raw_suffix,
    )
    monitor = _settled_failed_monitor("build--mon", root, start_minute=2)
    cont = make_agent(
        "build--1",
        "DONE",
        start_minute=3,
        clan="research",
        generation="gen-1",
        agent_session="build",
        role="code",
        parent=root.raw_suffix,
    )
    root.runtime_children = [starter, monitor, cont]
    rows = [root, starter, monitor, cont]
    _apply_status_overrides(rows)
    projected = project_clan_tree(rows)

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        projected,
        panel_collapsed=True,
        now=NOW,
    )

    assert snapshot.status != "FAILED"
    assert snapshot.status_bucket != "Failed"


def test_real_failed_agent_still_fails_tribe() -> None:
    failed = make_agent("oops", "FAILED", start_minute=0)

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        [failed],
        panel_collapsed=True,
        now=NOW,
    )

    assert snapshot.status == "FAILED"
    assert snapshot.status_bucket == "Failed"


def _research_clan(*members: tuple[str, str]) -> list[Agent]:
    return project_clan_tree(
        [
            make_agent(
                f"research.{name}",
                status,
                start_minute=minute,
                clan="research",
                generation="gen-1",
            )
            for minute, (name, status) in enumerate(members)
        ]
    )


@pytest.mark.parametrize("sibling", ["DONE", "RUNNING", "FAILED"])
def test_clan_with_lone_hijacked_member_is_stopped_on_every_surface(
    sibling: str,
) -> None:
    rows = _research_clan(("held", "HIJACKED"), ("other", sibling))
    clan = rows[0]

    snapshot = build_agent_tribe_summary_snapshot(
        "epic", rows, panel_collapsed=True, now=NOW
    )

    assert (clan.status, agent_status_bucket(clan)) == ("HIJACKED", "Stopped")
    unit = snapshot.units[0]
    assert (unit.status, unit.status_bucket) == ("HIJACKED", "Stopped")
    assert (snapshot.status, snapshot.status_bucket) == ("HIJACKED", "Stopped")
    assert collect_agent_wait_status_maps(rows).buckets["research"] == "Stopped"


@pytest.mark.parametrize("label", ["QUESTION", "WAITING INPUT"])
def test_clan_live_monitor_label_stays_running_on_every_surface(label: str) -> None:
    rows = _research_clan(("monitor", label), ("other", "DONE"))
    monitor = next(row for row in rows if row.agent_name == "research.monitor")
    monitor.status_bucket = "Running"
    monitor.monitor_start_status = label
    monitor.monitor_stop_status = "ANSWERED"
    monitor.monitor_state = "running"
    rows = project_clan_tree(rows)

    snapshot = build_agent_tribe_summary_snapshot(
        "epic", rows, panel_collapsed=True, now=NOW
    )

    assert agent_status_bucket(rows[0]) == "Running"
    assert snapshot.units[0].status_bucket == "Running"
    assert (snapshot.status, snapshot.status_bucket) == ("RUNNING", "Running")
    assert collect_agent_wait_status_maps(rows).buckets["research"] == "Running"
