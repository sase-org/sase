"""Live follow-up receipts keep session, clan, workflow, and fork aggregates waiting."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.core.wait_dependency_resolution import WaitDependencyIndex
from tests._agent_names_fixtures import make_agent
from tests._monitor_wait_dependency_helpers import (
    agent_session_fork_source,
    assign_clan,
    identity_dep,
    monitor_handoff_agent_session,
    update_meta,
    write_monitor_done,
)
from tests._monitor_wait_dependency_live_receipt_helpers import (
    FOLLOWUP,
    build_index,
    failed_handoff,
    write_live_receipt,
)


def _completed_handoff(tmp_path: Path) -> tuple[Path, Path]:
    root_dir, monitor_dir, _ = monitor_handoff_agent_session(
        tmp_path,
        monitor_state="completed",
        successor_outcome=None,
    )
    return root_dir, monitor_dir


def _assert_aggregates_wait(index: WaitDependencyIndex, monitor_dir: Path) -> None:
    session = index.agent_session_candidate("monitor-lane")
    assert session is not None
    assert session.is_failed is False
    assert session.is_resolved is False
    assert index.is_resolved("monitor-lane") is False
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == ()
    assert index.terminal_blocking_artifacts_for_hood("monitor-lane") == ()
    monitor = index.artifacts_by_dir[str(monitor_dir)]
    assert index.terminal_blocking_artifacts_for_name("monitor-lane--mon") == (monitor,)


@pytest.mark.parametrize("followup_outcome", ["launched", "launched-degraded"])
@pytest.mark.parametrize("identity_in_done", [False, True])
def test_live_receipt_suppresses_failed_monitor_alerts(
    tmp_path: Path,
    followup_outcome: str,
    identity_in_done: bool,
) -> None:
    root_dir, monitor_dir = failed_handoff(
        tmp_path,
        followup_outcome=followup_outcome,
        identity_in_done=identity_in_done,
    )
    assign_clan(root_dir, monitor_dir, generation=root_dir.name)
    write_live_receipt(monitor_dir)
    index = build_index(tmp_path)

    _assert_aggregates_wait(index, monitor_dir)
    clan = index.clan_candidate("monitor-lane")
    assert clan is not None
    assert clan.is_failed is False
    assert clan.is_resolved is False
    workflow = index.workflow_candidate("monitor-lane")
    assert workflow is not None
    assert workflow.is_resolved is False
    assert (
        index.fork_source_status(
            agent_session_fork_source(root_dir, name="monitor-lane")
        ).state
        == "waiting"
    )
    assert (
        index.fork_source_status(
            {
                "kind": "clan",
                "name": "monitor-lane",
                "generation": root_dir.name,
            }
        ).state
        == "waiting"
    )
    assert (
        index.fork_source_status({"kind": "clan", "name": "monitor-lane"}).state
        == "waiting"
    )
    assert (
        index.fork_source_status({"kind": "agent", "name": "monitor-lane"}).state
        == "waiting"
    )


def test_nested_agent_session_turn_scan_record_is_inflight(tmp_path: Path) -> None:
    root_dir = make_agent(
        tmp_path,
        "proj",
        "20260813085800",
        "monitor-lane--plan",
        workflow_name="monitor-lane",
        agent_session="monitor-lane",
        role_suffix="--plan",
        done=True,
        outcome="completed",
    )
    monitor_dir = tmp_path / "nested-mon"
    monitor_dir.mkdir()
    turn = {
        "kind": "monitor",
        "state": "timeout",
        "followup_outcome": "launched",
        "followup_agent": FOLLOWUP,
    }
    index = WaitDependencyIndex.empty()
    index.add_scan_record(
        root_dir,
        json.loads((root_dir / "agent_meta.json").read_text(encoding="utf-8")),
        project_name="proj",
        done_data=json.loads((root_dir / "done.json").read_text(encoding="utf-8")),
    )
    index.add_scan_record(
        monitor_dir,
        {
            "name": "monitor-lane--mon",
            "workflow_name": "monitor-lane",
            "agent_session": "monitor-lane",
            "role_suffix": "--mon",
            "agent_session_role": "monitor",
            "parent_timestamp": root_dir.name,
            "agent_session_turn": turn,
        },
        project_name="proj",
        done_data={
            "outcome": "monitored",
            "monitor_state": "timeout",
            "agent_session_turn": turn,
        },
    )
    write_live_receipt(monitor_dir)
    session = index.agent_session_candidate("monitor-lane")
    assert session is not None
    assert session.is_failed is False
    assert session.is_resolved is False
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == ()


def test_unrelated_failed_clan_sibling_still_fails(tmp_path: Path) -> None:
    root_dir, monitor_dir = failed_handoff(tmp_path)
    assign_clan(root_dir, monitor_dir, generation=root_dir.name)
    sibling = make_agent(
        tmp_path,
        "proj",
        "20260813085900",
        "other-failed",
        workflow_name="other",
        agent_session="other",
        done=True,
        outcome="failed",
        extra_meta={
            "agent_clan": "monitor-lane",
            "agent_clan_generation": root_dir.name,
        },
    )
    write_live_receipt(monitor_dir)
    index = build_index(tmp_path)
    clan = index.clan_candidate("monitor-lane")
    assert clan is not None
    assert clan.is_failed is True
    assert index.artifacts_by_dir[str(sibling)].is_failed is True
    session = index.agent_session_candidate("monitor-lane")
    assert session is not None
    assert session.is_failed is False


def test_failed_starter_with_live_receipt_is_not_failed(tmp_path: Path) -> None:
    root_dir = make_agent(
        tmp_path,
        "proj",
        "20260813085800",
        "monitor-lane--plan",
        workflow_name="monitor-lane",
        agent_session="monitor-lane",
        role_suffix="--plan",
        done=True,
        outcome="failed",
    )
    monitor_dir = make_agent(
        tmp_path,
        "proj",
        "20260813090000",
        "monitor-lane--mon",
        workflow_name="monitor-lane",
        agent_session="monitor-lane",
        role_suffix="--mon",
        parent_timestamp=root_dir.name,
    )
    update_meta(
        monitor_dir,
        monitor_state="completed",
        monitor_followup_outcome="launched",
        monitor_followup_agent=FOLLOWUP,
    )
    write_monitor_done(
        monitor_dir,
        monitor_state="completed",
        followup_outcome="launched",
        followup_agent=FOLLOWUP,
    )
    write_live_receipt(monitor_dir)
    index = build_index(tmp_path)
    session = index.agent_session_candidate("monitor-lane")
    assert session is not None
    assert session.is_failed is False
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == ()


def test_monitor_parented_to_another_turn_leaves_unrelated_failure(
    tmp_path: Path,
) -> None:
    failed = make_agent(
        tmp_path,
        "proj",
        "20260813085800",
        "monitor-lane--plan",
        workflow_name="monitor-lane",
        agent_session="monitor-lane",
        role_suffix="--plan",
        done=True,
        outcome="failed",
    )
    other = make_agent(
        tmp_path,
        "proj",
        "20260813085900",
        "monitor-lane--code",
        workflow_name="monitor-lane",
        agent_session="monitor-lane",
        role_suffix="--code",
        parent_timestamp=failed.name,
        done=True,
        outcome="completed",
    )
    monitor_dir = make_agent(
        tmp_path,
        "proj",
        "20260813090000",
        "monitor-lane--mon",
        workflow_name="monitor-lane",
        agent_session="monitor-lane",
        role_suffix="--mon",
        parent_timestamp=other.name,
    )
    update_meta(
        monitor_dir,
        monitor_state="timeout",
        monitor_followup_outcome="launched",
        monitor_followup_agent=FOLLOWUP,
    )
    write_monitor_done(monitor_dir, followup_agent=FOLLOWUP)
    write_live_receipt(monitor_dir)
    index = build_index(tmp_path)
    session = index.agent_session_candidate("monitor-lane")
    assert session is not None
    assert session.is_failed is True
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == (
        index.artifacts_by_dir[str(failed)],
    )


def test_successful_members_with_booting_successor_stay_unresolved(
    tmp_path: Path,
) -> None:
    root_dir, monitor_dir = _completed_handoff(tmp_path)
    assign_clan(root_dir, monitor_dir, generation=root_dir.name)
    write_live_receipt(monitor_dir)
    index = build_index(tmp_path)
    clan = index.clan_candidate("monitor-lane")
    assert clan is not None
    assert clan.is_resolved is False
    workflow = index.workflow_candidate("monitor-lane")
    assert workflow is not None
    assert workflow.is_resolved is False
    assert index.hood_status(
        "monitor-lane", launched_at_or_before="20260813090200"
    ).state == ("waiting")
    assert index.is_resolved("monitor-lane") is False
    assert (
        index.fork_source_status(
            agent_session_fork_source(root_dir, name="monitor-lane")
        ).state
        == "waiting"
    )


def test_pinned_turn_fork_releases_while_session_and_name_wait(tmp_path: Path) -> None:
    root_dir, monitor_dir = failed_handoff(tmp_path)
    write_live_receipt(monitor_dir)
    index = build_index(tmp_path)
    assert (
        index.fork_source_status(
            agent_session_fork_source(root_dir, name="monitor-lane")
        ).state
        == "waiting"
    )
    assert (
        index.fork_source_status({"kind": "agent", "name": "monitor-lane"}).state
        == "waiting"
    )
    turn_fork = {
        **identity_dep(monitor_dir, name="monitor-lane--mon"),
        "kind": "agent",
        "target": "turn",
        "turn_name": "monitor-lane--mon",
    }
    assert index.fork_source_status(turn_fork).state == "resolved"


def test_unrelated_clan_generation_is_not_inflight(tmp_path: Path) -> None:
    root_dir, monitor_dir = failed_handoff(tmp_path)
    assign_clan(root_dir, monitor_dir, generation=root_dir.name)
    older = make_agent(
        tmp_path,
        "proj",
        "20260813085000",
        "old-clan--plan",
        workflow_name="old-clan",
        agent_session="old-clan",
        role_suffix="--plan",
        done=True,
        outcome="failed",
        extra_meta={
            "agent_clan": "monitor-lane",
            "agent_clan_generation": "20260813085000",
        },
    )
    write_live_receipt(monitor_dir)
    index = build_index(tmp_path)
    assert (
        index.fork_source_status(
            {
                "kind": "clan",
                "name": "monitor-lane",
                "generation": "20260813085000",
            }
        ).state
        == "resolved"
    )
    assert index.artifacts_by_dir[str(older)].is_failed is True
