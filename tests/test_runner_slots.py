"""Unit tests for runner-slot occupancy accounting."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from sase.core.agent_scan_wire import (
    AgentArtifactRecordWire,
    AgentMetaWire,
    WaitingMarkerWire,
)
from sase.core.paths import sase_projects_dir
from sase.core.runner_slots import (
    _scan_cache,
    is_runner_slot_user_agent_record,
    live_runner_slot_waiters,
    load_or_refresh_runner_slot_scan,
    runner_capacity_snapshot,
    runner_slot_candidate_record,
    running_agent_slot_count,
)
from sase.core.runner_slots._admission_capacity_records import (
    capacity_record_from_scan,
)
from tests._runner_slots_helpers import _always_live, _live_unless_stopped, _record


def _candidate_record(artifacts_dir: str) -> dict[str, object]:
    return runner_slot_candidate_record(
        artifacts_dir=artifacts_dir,
        timestamp="20260712120100",
        slot_requested_at="2026-07-12T12:01:00Z",
        wait_runners=None,
        wait_runners_explicit=False,
        wait_priority=10,
        queue_weight=1.0,
        queue_weight_explicit=False,
        eligible_since=None,
    )


def test_running_agent_slot_count_uses_live_started_agent_session_occupancy() -> None:
    records = [
        _record("/a", pid=1, run_started=True),
        _record("/starting", pid=2),
        _record(
            "/child",
            pid=3,
            run_started=True,
            parent_timestamp="parent",
            agent_session="session-b",
        ),
        _record(
            "/parallel-child",
            pid=7,
            run_started=True,
            parent_timestamp="parent",
            agent_session="session-b",
            agent_session_parallel=True,
        ),
        _record("/step", pid=4, run_started=True, appears_as_agent=False),
        _record("/done", pid=5, run_started=True, done=True),
        _record("/dead", pid=6, run_started=True),
    ]

    # /a is its own agent session (1). session-b's live serial child holds the
    # agent session's one slot (1) and its live parallel sibling holds its own
    # slot on top of that (1). /starting (not started), /step (not an agent),
    # /done, and /dead (not live) contribute nothing.
    assert (
        running_agent_slot_count(records, lambda record: record.agent_meta.pid != 6)
        == 3
    )  # type: ignore[union-attr]


def test_multiplier_waiter_projects_resolved_admission_limit() -> None:
    """A multiplier survives the scan projection into the live waiter view."""
    record = _record(
        "/multiplier",
        requested_at="2026-09-25T12:00:00Z",
        queue_weight=0.25,
        queue_weight_explicit=True,
    )
    assert record.waiting is not None
    record = replace(
        record,
        waiting=replace(record.waiting, queue_capacity_multiplier=1.5),
    )

    snapshot = runner_capacity_snapshot([record], _always_live, effective_limit=5.0)
    (waiter,) = live_runner_slot_waiters([record], _always_live, effective_limit=5.0)

    assert snapshot["waiters"][0]["queue_capacity_multiplier"] == 1.5
    assert snapshot["waiters"][0]["admission_limit"] == 8.0
    assert waiter.queue_capacity is None
    assert waiter.queue_capacity_multiplier == 1.5
    assert waiter.admission_limit == 8.0


def test_fraction_waiter_tracks_live_limit_without_rewriting_the_budget() -> None:
    busy = _record(
        "/busy", run_started=True, queue_weight=12.0, queue_weight_explicit=True
    )
    waiter = _record("/scaled", requested_at="2026-12-30T12:00:00Z")
    assert waiter.waiting is not None
    marker = replace(waiter.waiting, queue_capacity_multiplier=0.625)
    records = [busy, replace(waiter, waiting=marker)]
    for limit, budget, eligible in [
        (19, 12.0, False),
        (20, 13.0, True),
        (32, 20.0, True),
    ]:
        snapshot = runner_capacity_snapshot(
            records, _always_live, effective_limit=limit
        )
        (scaled,) = snapshot["waiters"]
        assert snapshot["occupied_capacity"] == 12.0
        assert (
            scaled["queue_capacity_multiplier"]
            == marker.queue_capacity_multiplier
            == 0.625
        )
        assert scaled["admission_limit"] == budget
        assert scaled["eligible"] is eligible


def _multiplier_queue_records() -> list[AgentArtifactRecordWire]:
    """16 of 20 units in use, then a ``0.6x`` waiter ahead of a default one."""
    scaled = _record("/scaled", requested_at="2026-12-30T12:00:00Z")
    assert scaled.waiting is not None and scaled.agent_meta is not None
    return [
        _record(
            "/busy", run_started=True, queue_weight=16.0, queue_weight_explicit=True
        ),
        replace(
            scaled,
            agent_meta=replace(scaled.agent_meta, queue_capacity_multiplier=0.6),
            waiting=replace(scaled.waiting, queue_capacity_multiplier=0.6),
        ),
        _record("/default", requested_at="2026-12-30T12:01:00Z"),
    ]


def _through_the_cache_file(
    records: list[AgentArtifactRecordWire],
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> list[AgentArtifactRecordWire]:
    """Write *records* to the shared scan cache and read them as another process."""
    monkeypatch.setenv("SASE_HOME", str(home))
    options = {"max_age": 60.0, "now": 1_000.0, "token": "token"}
    load_or_refresh_runner_slot_scan(lambda: records, **options)  # type: ignore[arg-type]
    assert (home / "runner_slots.scan.json").is_file()
    # This process kept its original records, which would hide a lossy read.
    monkeypatch.setattr(_scan_cache, "_parsed_scan_cache", None)

    def _rescan() -> list[AgentArtifactRecordWire]:
        raise AssertionError("the cached scan must be reused")

    return load_or_refresh_runner_slot_scan(_rescan, **options)  # type: ignore[arg-type]


@pytest.mark.parametrize("cached", [False, True])
def test_multiplier_admission_is_the_same_from_a_scan_and_from_the_cache(
    cached: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = _multiplier_queue_records()
    if cached:
        records = _through_the_cache_file(records, tmp_path / "home", monkeypatch)
        assert records[1].agent_meta is not None and records[1].waiting is not None
        assert records[1].agent_meta.queue_capacity_multiplier == 0.6
        assert records[1].waiting.queue_capacity_multiplier == 0.6

    snapshot = runner_capacity_snapshot(records, _always_live, effective_limit=20.0)
    waiters = {waiter["artifact_dir"]: waiter for waiter in snapshot["waiters"]}
    assert snapshot["occupied_capacity"] == 16.0
    assert waiters["/scaled"]["admission_limit"] == 12.0
    assert waiters["/scaled"]["eligible"] is False
    assert waiters["/default"]["admission_limit"] == 20.0
    assert waiters["/default"]["eligible"] is True

    candidate = _candidate_record("/default")
    decision = runner_capacity_snapshot(
        records, _always_live, effective_limit=20.0, candidate=candidate
    )["candidate_decision"]
    assert decision["eligible"] is True
    assert decision["blockers"] == []


def test_runner_slot_user_agent_record_predicate_covers_admission_cases() -> None:
    root = _record("/root")
    parallel_child = _record(
        "/parallel",
        parent_timestamp="parent",
        agent_session_parallel=True,
    )
    serial_child = _record("/serial", parent_timestamp="parent")
    done = _record("/done", done=True)

    assert is_runner_slot_user_agent_record(root)
    assert is_runner_slot_user_agent_record(parallel_child)
    assert not is_runner_slot_user_agent_record(serial_child)
    assert not is_runner_slot_user_agent_record(done)


def test_standalone_agent_occupies_one_slot() -> None:
    records = [_record("/standalone", run_started=True)]

    assert running_agent_slot_count(records, _always_live) == 1


def test_root_plus_live_serial_child_occupies_exactly_one_slot() -> None:
    records = [
        _record("/root", agent_session="fam", run_started=True),
        _record(
            "/serial",
            agent_session="fam",
            parent_timestamp="root_ts",
            run_started=True,
        ),
    ]

    assert running_agent_slot_count(records, _always_live) == 1


def test_dead_root_with_live_monitor_member_still_occupies_one_slot() -> None:
    records = [
        _record("/root", agent_session="fam", run_started=True),
        _record(
            "/monitor",
            agent_session="fam",
            agent_session_role="monitor",
            monitor_id="mon-1",
        ),
    ]

    def is_live(record: AgentArtifactRecordWire) -> bool:
        return record.artifact_dir != "/root"

    assert running_agent_slot_count(records, is_live) == 1


def test_settled_monitor_with_live_followup_still_occupies_one_slot() -> None:
    records = [
        _record("/root", agent_session="fam", run_started=True, done=True),
        _record(
            "/monitor",
            agent_session="fam",
            agent_session_role="monitor",
            monitor_id="mon-1",
            done=True,
        ),
        _record(
            "/followup",
            agent_session="fam",
            parent_timestamp="/root",
            run_started=True,
        ),
    ]

    assert running_agent_slot_count(records, _always_live) == 1


def test_monitor_followup_handoff_counts_live_monitor_before_successor_starts() -> None:
    records = [
        _record(
            "/monitor",
            agent_session="fam",
            agent_session_role="monitor",
            monitor_id="mon-1",
        ),
        _record(
            "/followup",
            agent_session="fam",
            parent_timestamp="monitor_ts",
        ),
    ]

    assert running_agent_slot_count(records, _live_unless_stopped) == 1


def test_monitor_followup_handoff_overlap_counts_one_slot() -> None:
    records = [
        _record(
            "/monitor",
            agent_session="fam",
            agent_session_role="monitor",
            monitor_id="mon-1",
        ),
        _record(
            "/followup",
            agent_session="fam",
            parent_timestamp="monitor_ts",
            run_started=True,
        ),
    ]

    assert running_agent_slot_count(records, _live_unless_stopped) == 1


def test_stopped_monitor_with_started_followup_counts_one_slot() -> None:
    records = [
        _record(
            "/monitor",
            agent_session="fam",
            agent_session_role="monitor",
            monitor_id="mon-1",
            stopped_at="2026-09-06T12:00:00+00:00",
        ),
        _record(
            "/followup",
            agent_session="fam",
            parent_timestamp="monitor_ts",
            run_started=True,
        ),
    ]

    assert running_agent_slot_count(records, _live_unless_stopped) == 1


def test_stopped_monitor_before_followup_start_documents_old_gap() -> None:
    records = [
        _record(
            "/monitor",
            agent_session="fam",
            agent_session_role="monitor",
            monitor_id="mon-1",
            stopped_at="2026-09-06T12:00:00+00:00",
        ),
        _record(
            "/followup",
            agent_session="fam",
            parent_timestamp="monitor_ts",
        ),
    ]

    assert running_agent_slot_count(records, _live_unless_stopped) == 0


def test_two_independent_agent_sessions_occupy_two_slots() -> None:
    records = [
        _record("/a", agent_session="fam-a", run_started=True),
        _record("/b", agent_session="fam-b", run_started=True),
    ]

    assert running_agent_slot_count(records, _always_live) == 2


def test_clan_members_launched_independently_count_individually() -> None:
    records = [
        _record("/clan-a", run_started=True),
        _record("/clan-b", run_started=True),
    ]

    assert running_agent_slot_count(records, _always_live) == 2


def test_live_parallel_agent_session_members_count_individually() -> None:
    records = [
        _record("/root", agent_session="fam", run_started=True, done=True),
        _record(
            "/parallel-1",
            agent_session="fam",
            parent_timestamp="/root",
            agent_session_parallel=True,
            run_started=True,
        ),
        _record(
            "/parallel-2",
            agent_session="fam",
            parent_timestamp="/root",
            agent_session_parallel=True,
            run_started=True,
        ),
    ]

    assert running_agent_slot_count(records, _always_live) == 2


def test_pending_question_on_agent_sessions_only_live_shell_frees_its_slot() -> None:
    records = [
        _record(
            "/root",
            agent_session="fam",
            run_started=True,
            pending_question=True,
        ),
    ]

    assert running_agent_slot_count(records, _always_live) == 0


def test_done_marker_and_dead_pid_members_do_not_occupy() -> None:
    records = [
        _record("/done", agent_session="fam", run_started=True, done=True),
        _record("/dead", agent_session="fam", run_started=True),
    ]

    def is_live(record: AgentArtifactRecordWire) -> bool:
        return record.artifact_dir != "/dead"

    assert running_agent_slot_count(records, is_live) == 0


def test_monitor_member_with_pid_but_no_run_started_at_occupies_one_slot() -> None:
    records = [_record("/monitor", agent_session_role="monitor", monitor_id="mon-1")]

    assert running_agent_slot_count(records, _always_live) == 1


def test_inherited_monitor_id_without_monitor_role_uses_run_started_at() -> None:
    records = [
        _record("/starter", agent_session_role="root", monitor_id="mon-1"),
        _record("/followup", agent_session_role="code", monitor_id="mon-1"),
    ]

    assert running_agent_slot_count(records, _always_live) == 0


def test_non_agent_workflow_step_record_does_not_occupy() -> None:
    records = [_record("/step", run_started=True, appears_as_agent=False)]

    assert running_agent_slot_count(records, _always_live) == 0


def test_records_from_two_projects_sharing_an_agent_session_name_count_separately() -> (
    None
):
    records = [
        _record("/a", project_name="proj-a", agent_session="fam", run_started=True),
        _record("/b", project_name="proj-b", agent_session="fam", run_started=True),
    ]

    assert running_agent_slot_count(records, _always_live) == 2


def test_question_paused_root_yields_until_pause_marker_is_removed() -> None:
    records = [
        _record("/ordinary", pid=1, run_started=True),
        _record("/question", pid=2, run_started=True, pending_question=True),
    ]

    assert running_agent_slot_count(records, lambda _record: True) == 1

    resumed = [
        _record("/ordinary", pid=1, run_started=True),
        _record("/question", pid=2, run_started=True),
    ]
    assert running_agent_slot_count(resumed, lambda _record: True) == 2


def test_runner_slot_candidate_record_resolves_sharded_layout_project_name() -> None:
    artifacts_dir = str(
        sase_projects_dir()
        / "proj"
        / "artifacts"
        / "ace-run"
        / "202607"
        / "12"
        / "20260712120100"
    )

    candidate = _candidate_record(artifacts_dir)

    assert candidate["project_name"] == "proj"
    assert candidate["workflow_dir_name"] == "ace-run"


def test_runner_slot_candidate_record_falls_back_for_unparseable_artifact_dir() -> None:
    artifacts_dir = "/tmp/elsewhere/proj/artifacts/ace-run/20260712120100"

    candidate = _candidate_record(artifacts_dir)

    assert candidate["project_name"] == "proj"
    assert candidate["workflow_dir_name"] == "ace-run"


def test_edited_multiplier_marker_clears_stale_meta_integer_capacity() -> None:
    """Regression for sase-295: a 0.6x marker must not inherit stale meta 3."""
    base = _record("/edited", requested_at="2026-09-25T12:00:00Z")
    assert base.agent_meta is not None
    assert base.waiting is not None
    edited = replace(
        base,
        agent_meta=replace(
            base.agent_meta,
            queue_capacity=3,
            queue_capacity_explicit=True,
            wait_runners=3,
            wait_runners_explicit=True,
        ),
        waiting=WaitingMarkerWire(
            slot_requested_at="2026-09-25T12:00:00Z",
            queue_capacity=None,
            queue_capacity_explicit=False,
            wait_runners=None,
            wait_runners_explicit=False,
            queue_capacity_multiplier=0.6,
        ),
    )

    projected = capacity_record_from_scan(edited, _always_live)

    assert projected["queue_capacity"] is None
    assert projected["wait_runners"] is None
    assert projected["queue_capacity_multiplier"] == 0.6
    assert projected["queue_capacity_explicit"] is False
    assert projected["wait_runners_explicit"] is False


def test_capacity_record_from_scan_handles_legacy_fallback_and_non_parked_precedence() -> (
    None
):
    base = _record("/fallback", requested_at="2026-09-25T12:00:00Z")
    meta_legacy = AgentMetaWire(pid=100, wait_runners=3, wait_runners_explicit=True)

    implicit_zero = capacity_record_from_scan(
        replace(
            base,
            agent_meta=meta_legacy,
            waiting=WaitingMarkerWire(
                slot_requested_at="2026-09-25T12:00:00Z",
                wait_runners=0,
                wait_runners_explicit=False,
            ),
        ),
        _always_live,
    )
    assert implicit_zero["queue_capacity"] == 3
    assert implicit_zero["wait_runners"] == 3
    assert implicit_zero["queue_capacity_explicit"] is True
    assert implicit_zero["queue_capacity_multiplier"] is None

    explicit_zero = capacity_record_from_scan(
        replace(
            base,
            agent_meta=meta_legacy,
            waiting=WaitingMarkerWire(
                slot_requested_at="2026-09-25T12:00:00Z",
                wait_runners=0,
                wait_runners_explicit=True,
            ),
        ),
        _always_live,
    )
    assert explicit_zero["queue_capacity"] == 0
    assert explicit_zero["queue_capacity_explicit"] is True

    implicit_default = capacity_record_from_scan(
        replace(
            base,
            agent_meta=AgentMetaWire(pid=100),
            waiting=WaitingMarkerWire(
                slot_requested_at="2026-09-25T12:00:00Z",
                queue_capacity=0,
                queue_capacity_explicit=False,
            ),
        ),
        _always_live,
    )
    assert implicit_default["queue_capacity"] == 0
    assert implicit_default["queue_capacity_explicit"] is False
    assert implicit_default["queue_capacity_multiplier"] is None

    non_parked = capacity_record_from_scan(
        replace(
            base,
            agent_meta=meta_legacy,
            waiting=WaitingMarkerWire(
                queue_capacity=5,
                wait_runners=2,
                queue_capacity_multiplier=0.5,
                queue_capacity_explicit=False,
            ),
        ),
        _always_live,
    )
    assert non_parked["queue_capacity"] == 5
    assert non_parked["queue_capacity_multiplier"] is None
    assert non_parked["queue_capacity_explicit"] is False
