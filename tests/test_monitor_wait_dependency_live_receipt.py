"""Live monitor follow-up receipts keep wait aggregates from false alerts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.core.wait_dependency_resolution import (
    WaitDependencyIndex,
    build_wait_dependency_index,
    dependency_resolution_status,
)
from sase.core.wait_dependency_resolution._index_inflight import (
    inflight_monitor_dirs_for_members,
)
from sase.monitor.delivery_receipts import receiver_launches_for_identity
from sase.notifications.store import load_notifications
from tests._agent_names_fixtures import DEAD_PID, make_agent
from tests._axe_chop_wait_checks_helpers import make_waiting_agent, run_wait_checks
from tests._monitor_wait_dependency_helpers import (
    _agent_session_fork_source,
    _identity_dep,
    _update_meta,
    _write_monitor_done,
    assign_clan,
    live_receiver_process,
    monitor_handoff_agent_session,
    write_receiver_launch_receipt,
)

FOLLOWUP = "monitor-lane--1"


def _index(tmp_path: Path) -> WaitDependencyIndex:
    return build_wait_dependency_index(
        "proj",
        projects_root=tmp_path / ".sase/projects",
    )


def _write_live_receipt(
    monitor_dir: Path,
    *,
    identity: str = FOLLOWUP,
    receiver_artifacts_dir: str | None = None,
    **kwargs: Any,
) -> Path:
    pid, token = live_receiver_process()
    return write_receiver_launch_receipt(
        monitor_dir,
        identity=identity,
        pid=pid,
        process_identity=token,
        receiver_artifacts_dir=receiver_artifacts_dir,
        **kwargs,
    )


def _write_dead_receipt(
    monitor_dir: Path,
    *,
    identity: str = FOLLOWUP,
    receiver_artifacts_dir: str | None = None,
    **kwargs: Any,
) -> Path:
    return write_receiver_launch_receipt(
        monitor_dir,
        identity=identity,
        pid=DEAD_PID,
        process_identity="boot:1",
        receiver_artifacts_dir=receiver_artifacts_dir,
        **kwargs,
    )


def _failed_handoff(
    tmp_path: Path,
    *,
    followup_outcome: str = "launched",
    identity_in_done: bool = False,
) -> tuple[Path, Path]:
    root_dir, monitor_dir, _ = monitor_handoff_agent_session(
        tmp_path,
        followup_outcome=followup_outcome,
        successor_outcome=None,
    )
    if identity_in_done:
        _update_meta(monitor_dir, monitor_followup_agent=None)
        meta_path = monitor_dir / "agent_meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.pop("monitor_followup_agent", None)
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        _write_monitor_done(
            monitor_dir,
            monitor_state="timeout",
            followup_outcome=followup_outcome,
            followup_agent=FOLLOWUP,
        )
    return root_dir, monitor_dir


def _completed_handoff(tmp_path: Path) -> tuple[Path, Path]:
    root_dir, monitor_dir, _ = monitor_handoff_agent_session(
        tmp_path,
        monitor_state="completed",
        successor_outcome=None,
    )
    return root_dir, monitor_dir


def _failed_root_handoff(tmp_path: Path) -> tuple[Path, Path]:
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
    _update_meta(
        monitor_dir,
        monitor_state="completed",
        monitor_followup_outcome="launched",
        monitor_followup_agent=FOLLOWUP,
    )
    _write_monitor_done(
        monitor_dir,
        monitor_state="completed",
        followup_outcome="launched",
        followup_agent=FOLLOWUP,
    )
    return root_dir, monitor_dir


def _scan_member(index: WaitDependencyIndex, artifact_dir: Path) -> None:
    done_path = artifact_dir / "done.json"
    index.add_scan_record(
        artifact_dir,
        json.loads((artifact_dir / "agent_meta.json").read_text(encoding="utf-8")),
        project_name="proj",
        done_data=(
            json.loads(done_path.read_text(encoding="utf-8"))
            if done_path.exists()
            else None
        ),
    )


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
    root_dir, monitor_dir = _failed_handoff(
        tmp_path,
        followup_outcome=followup_outcome,
        identity_in_done=identity_in_done,
    )
    assign_clan(root_dir, monitor_dir, generation=root_dir.name)
    _write_live_receipt(monitor_dir)
    index = _index(tmp_path)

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
            _agent_session_fork_source(root_dir, name="monitor-lane")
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
    _write_live_receipt(monitor_dir)
    session = index.agent_session_candidate("monitor-lane")
    assert session is not None
    assert session.is_failed is False
    assert session.is_resolved is False
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == ()


def test_unrelated_failed_clan_sibling_still_fails(tmp_path: Path) -> None:
    root_dir, monitor_dir = _failed_handoff(tmp_path)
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
    _write_live_receipt(monitor_dir)
    index = _index(tmp_path)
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
    _update_meta(
        monitor_dir,
        monitor_state="completed",
        monitor_followup_outcome="launched",
        monitor_followup_agent=FOLLOWUP,
    )
    _write_monitor_done(
        monitor_dir,
        monitor_state="completed",
        followup_outcome="launched",
        followup_agent=FOLLOWUP,
    )
    _write_live_receipt(monitor_dir)
    index = _index(tmp_path)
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
    _update_meta(
        monitor_dir,
        monitor_state="timeout",
        monitor_followup_outcome="launched",
        monitor_followup_agent=FOLLOWUP,
    )
    _write_monitor_done(monitor_dir, followup_agent=FOLLOWUP)
    _write_live_receipt(monitor_dir)
    index = _index(tmp_path)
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
    _write_live_receipt(monitor_dir)
    index = _index(tmp_path)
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
            _agent_session_fork_source(root_dir, name="monitor-lane")
        ).state
        == "waiting"
    )


def test_pinned_turn_fork_releases_while_session_and_name_wait(tmp_path: Path) -> None:
    root_dir, monitor_dir = _failed_handoff(tmp_path)
    _write_live_receipt(monitor_dir)
    index = _index(tmp_path)
    assert (
        index.fork_source_status(
            _agent_session_fork_source(root_dir, name="monitor-lane")
        ).state
        == "waiting"
    )
    assert (
        index.fork_source_status({"kind": "agent", "name": "monitor-lane"}).state
        == "waiting"
    )
    turn_fork = {
        **_identity_dep(monitor_dir, name="monitor-lane--mon"),
        "kind": "agent",
        "target": "turn",
        "turn_name": "monitor-lane--mon",
    }
    assert index.fork_source_status(turn_fork).state == "resolved"


def test_waiter_self_exclusion_skips_the_receipt(tmp_path: Path) -> None:
    _root_dir, monitor_dir = _failed_handoff(tmp_path)
    _write_dead_receipt(monitor_dir)
    waiter = make_agent(
        tmp_path,
        "proj",
        "20260813090030",
        FOLLOWUP,
        workflow_name="waiter",
        agent_session="waiter",
    )
    index = _index(tmp_path)
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == (
        index.artifacts_by_dir[str(monitor_dir)],
    )
    assert (
        index.terminal_blocking_artifacts_for_name(
            "monitor-lane",
            exclude_artifact_dir=waiter,
        )
        == ()
    )


def test_hood_cutoff_before_the_receiver_keeps_the_blocker(tmp_path: Path) -> None:
    root_dir, monitor_dir = _failed_handoff(tmp_path)
    receiver_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run" / "20260813090100"
    receiver_dir.mkdir(parents=True)
    (receiver_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": FOLLOWUP,
                "agent_session": "monitor-lane",
                "parent_timestamp": root_dir.name,
            }
        ),
        encoding="utf-8",
    )
    _write_live_receipt(monitor_dir, receiver_artifacts_dir=str(receiver_dir))
    index = WaitDependencyIndex.empty()
    _scan_member(index, root_dir)
    _scan_member(index, monitor_dir)
    assert index.terminal_blocking_artifacts_for_hood(
        "monitor-lane",
        launched_at_or_before="20260813090030",
    ) == (index.artifacts_by_dir[str(monitor_dir)],)
    assert (
        index.terminal_blocking_artifacts_for_hood(
            "monitor-lane",
            launched_at_or_before="20260813090200",
        )
        == ()
    )


def test_unrelated_clan_generation_is_not_inflight(tmp_path: Path) -> None:
    root_dir, monitor_dir = _failed_handoff(tmp_path)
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
    _write_live_receipt(monitor_dir)
    index = _index(tmp_path)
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


@pytest.mark.parametrize(
    "variant",
    [
        "dead_pid",
        "wrong_identity",
        "absent_receipt",
        "remote",
        "missing_name",
    ],
)
def test_unproven_receipt_leaves_failed_monitor_reportable(
    tmp_path: Path,
    variant: str,
) -> None:
    root_dir, monitor_dir = _failed_handoff(tmp_path)
    if variant == "dead_pid":
        _write_dead_receipt(monitor_dir)
    elif variant == "wrong_identity":
        pid, token = live_receiver_process()
        write_receiver_launch_receipt(
            monitor_dir,
            identity="someone-else",
            pid=pid,
            process_identity=token,
        )
    elif variant == "remote":
        _update_meta(monitor_dir, source_machine="apollo")
        _write_live_receipt(monitor_dir)
    elif variant == "missing_name":
        _update_meta(monitor_dir, monitor_followup_agent=None)
        meta_path = monitor_dir / "agent_meta.json"
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        meta.pop("monitor_followup_agent", None)
        meta_path.write_text(json.dumps(meta), encoding="utf-8")
        _write_monitor_done(monitor_dir, followup_agent=None)
        _write_live_receipt(monitor_dir)
    index = _index(tmp_path)
    session = index.agent_session_candidate("monitor-lane")
    assert session is not None
    assert session.is_failed is True
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == (
        index.artifacts_by_dir[str(monitor_dir)],
    )
    assert (
        index.fork_source_status({"kind": "agent", "name": "monitor-lane"}).state
        == "resolved"
    )
    del root_dir


def test_index_build_does_not_probe_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _root_dir, monitor_dir = _failed_handoff(tmp_path)
    _write_live_receipt(monitor_dir)
    calls: list[tuple[str, str | None]] = []

    def boom(artifacts_dir: str | Path, identity: str | None = None) -> list[Any]:
        calls.append((str(artifacts_dir), identity))
        raise AssertionError("receipts must not be read during index construction")

    monkeypatch.setattr(
        "sase.monitor.delivery_receipts.receiver_launches_for_identity",
        boom,
    )
    index = _index(tmp_path)
    assert calls == []
    assert str(monitor_dir) in index.artifacts_by_dir


def test_receipts_are_cached_and_liveness_is_rechecked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _root_dir, monitor_dir = _failed_handoff(tmp_path)
    _write_live_receipt(monitor_dir)
    index = _index(tmp_path)
    real = receiver_launches_for_identity
    calls: list[tuple[str, str | None]] = []

    def counted(artifacts_dir: str | Path, identity: str | None) -> list[Any]:
        calls.append((str(artifacts_dir), identity))
        return real(artifacts_dir, identity)

    monkeypatch.setattr(
        "sase.monitor.delivery_receipts.receiver_launches_for_identity",
        counted,
    )
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == ()
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == ()
    assert calls == [(str(monitor_dir), FOLLOWUP)]

    monkeypatch.setattr(
        "sase.monitor.delivery_receipts.receiver_launch_strictly_alive",
        lambda *_args, **_kwargs: False,
    )
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == (
        index.artifacts_by_dir[str(monitor_dir)],
    )
    extra = make_agent(
        tmp_path,
        "proj",
        "20260813090300",
        "unrelated",
    )
    index.add_scan_record(
        extra,
        json.loads((extra / "agent_meta.json").read_text(encoding="utf-8")),
        project_name="proj",
    )
    assert index._receiver_launch_cache == {}


def test_already_present_successor_skips_receipt_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _root_dir, monitor_dir, successor = monitor_handoff_agent_session(
        tmp_path,
        successor_outcome="completed",
    )
    assert successor is not None
    _write_live_receipt(monitor_dir)
    index = _index(tmp_path)

    def boom(*_args: object, **_kwargs: object) -> list[Any]:
        raise AssertionError("present successor must not probe receipts")

    monkeypatch.setattr(
        "sase.monitor.delivery_receipts.receiver_launches_for_identity",
        boom,
    )
    assert index.is_resolved("monitor-lane")
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == ()


def test_stale_published_receiver_suppresses_alert(tmp_path: Path) -> None:
    root_dir, monitor_dir = _failed_handoff(tmp_path)
    receiver_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run" / "20260813090100"
    receiver_dir.mkdir(parents=True)
    (receiver_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": FOLLOWUP,
                "agent_session": "monitor-lane",
                "workflow_name": "monitor-lane",
                "parent_timestamp": root_dir.name,
            }
        ),
        encoding="utf-8",
    )
    _write_dead_receipt(monitor_dir, receiver_artifacts_dir=str(receiver_dir))
    index = WaitDependencyIndex.empty()
    _scan_member(index, root_dir)
    _scan_member(index, monitor_dir)
    session = index.agent_session_candidate("monitor-lane")
    assert session is not None
    assert session.is_failed is False
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == ()


def test_stale_published_wrong_session_does_not_suppress(tmp_path: Path) -> None:
    root_dir, monitor_dir = _failed_handoff(tmp_path)
    receiver_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run" / "20260813090100"
    receiver_dir.mkdir(parents=True)
    (receiver_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": FOLLOWUP,
                "agent_session": "other",
                "parent_timestamp": root_dir.name,
            }
        ),
        encoding="utf-8",
    )
    _write_dead_receipt(monitor_dir, receiver_artifacts_dir=str(receiver_dir))
    index = WaitDependencyIndex.empty()
    _scan_member(index, root_dir)
    _scan_member(index, monitor_dir)
    session = index.agent_session_candidate("monitor-lane")
    assert session is not None
    assert session.is_failed is True


def test_receiver_indexed_outside_the_entity_does_not_suppress(tmp_path: Path) -> None:
    _root_dir, monitor_dir = _failed_handoff(tmp_path)
    make_agent(
        tmp_path,
        "proj",
        "20260813090100",
        FOLLOWUP,
        workflow_name="other",
        agent_session="other",
        role_suffix="--1",
    )
    _write_live_receipt(
        monitor_dir,
        receiver_artifacts_dir=str(
            tmp_path / ".sase/projects/proj/artifacts/ace-run" / "20260813090100"
        ),
    )
    index = _index(tmp_path)
    session = index.agent_session_candidate("monitor-lane")
    assert session is not None
    assert session.is_failed is True
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == (
        index.artifacts_by_dir[str(monitor_dir)],
    )


def test_indexed_failed_successor_is_the_blocker(tmp_path: Path) -> None:
    _root_dir, monitor_dir, successor = monitor_handoff_agent_session(
        tmp_path,
        successor_outcome="failed",
    )
    assert successor is not None
    _write_live_receipt(monitor_dir)
    index = _index(tmp_path)
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == (
        index.artifacts_by_dir[str(successor)],
    )


def test_session_root_wait_for_artifacts_stays_quiet_through_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_dir, monitor_dir = _failed_root_handoff(tmp_path)
    waiter = make_waiting_agent(
        tmp_path,
        wait_for_artifacts=[_identity_dep(root_dir, name="monitor-lane")],
        suffix="20260813090200",
    )
    _write_live_receipt(monitor_dir)
    run_wait_checks(tmp_path, monkeypatch)
    assert not (waiter / "ready.json").exists()
    assert load_notifications() == []

    successor = make_agent(
        tmp_path,
        "proj",
        "20260813090100",
        FOLLOWUP,
        workflow_name="monitor-lane",
        agent_session="monitor-lane",
        role_suffix="--1",
        parent_timestamp=root_dir.name,
    )
    run_wait_checks(tmp_path, monkeypatch)
    assert not (waiter / "ready.json").exists()
    assert load_notifications() == []

    (successor / "done.json").write_text(
        json.dumps({"outcome": "failed"}),
        encoding="utf-8",
    )
    run_wait_checks(tmp_path, monkeypatch)
    assert not (waiter / "ready.json").exists()
    notes = load_notifications()
    assert notes
    assert notes[0].action == "ExpireWaiters"


def test_session_root_without_proof_alerts_on_failed_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_dir, _monitor_dir = _failed_root_handoff(tmp_path)
    waiter = make_waiting_agent(
        tmp_path,
        wait_for_artifacts=[_identity_dep(root_dir, name="monitor-lane")],
        suffix="20260813090200",
    )
    run_wait_checks(tmp_path, monkeypatch)
    assert not (waiter / "ready.json").exists()
    notes = load_notifications()
    assert notes
    assert notes[0].action == "ExpireWaiters"


def test_direct_turn_target_keeps_the_failed_monitor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _root_dir, monitor_dir = _failed_handoff(tmp_path)
    _write_live_receipt(monitor_dir)
    waiter = make_waiting_agent(
        tmp_path,
        wait_for_artifacts=[
            {
                **_identity_dep(monitor_dir, name="monitor-lane--mon"),
                "target": "turn",
                "turn_name": "monitor-lane--mon",
            }
        ],
        suffix="20260813090200",
    )
    run_wait_checks(tmp_path, monkeypatch)
    assert not (waiter / "ready.json").exists()
    notes = load_notifications()
    assert notes
    assert notes[0].action == "ExpireWaiters"


def test_fork_waiter_does_not_write_ready_while_followup_boots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_dir, monitor_dir = _failed_handoff(tmp_path)
    _write_live_receipt(monitor_dir)
    waiter = make_waiting_agent(
        tmp_path,
        wait_for_fork_sources=[
            _agent_session_fork_source(root_dir, name="monitor-lane")
        ],
        suffix="20260813090200",
    )
    run_wait_checks(tmp_path, monkeypatch)
    assert not (waiter / "ready.json").exists()
    assert load_notifications() == []


def test_wait_checks_reproduces_slow_bootstrap_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _root_dir, monitor_dir = _failed_handoff(tmp_path)
    bootstrap = make_agent(
        tmp_path,
        "proj",
        "20260813090100",
        FOLLOWUP,
        pid=DEAD_PID,
    )
    meta_path = bootstrap / "agent_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.pop("name", None)
    meta.pop("agent_session", None)
    meta["pid"] = DEAD_PID
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    _write_live_receipt(monitor_dir, receiver_artifacts_dir=str(bootstrap))
    waiter = make_waiting_agent(tmp_path, "monitor-lane", suffix="20260813090200")
    run_wait_checks(tmp_path, monkeypatch)
    assert not (waiter / "ready.json").exists()
    assert load_notifications() == []

    _write_dead_receipt(monitor_dir, receiver_artifacts_dir=str(bootstrap))
    run_wait_checks(tmp_path, monkeypatch)
    notes = load_notifications()
    assert notes
    assert notes[0].action == "ExpireWaiters"
    assert notes[0].sender == "wait_checks"


def test_inflight_helper_skips_remote_and_unrelated(tmp_path: Path) -> None:
    root_dir, monitor_dir = _failed_handoff(tmp_path)
    _update_meta(monitor_dir, source_machine="apollo")
    _write_live_receipt(monitor_dir)
    index = _index(tmp_path)
    members = tuple(index.artifacts_by_dir.values())
    with patch(
        "sase.monitor.delivery_receipts.receiver_launches_for_identity"
    ) as probe:
        inflight = inflight_monitor_dirs_for_members(
            index, members, kind="session", raw_generation=members
        )
        probe.assert_not_called()
    assert inflight == frozenset()
    del root_dir
