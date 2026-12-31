"""Runner-slot admission against parked markers read back by the Rust agent scan.

Other runner-slot tests build scan records from marker JSON in Python. These run
the real scanner, which is how every other waiter sees a parked launch's
authored capacity.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.ace.tui.models._loaders._meta_enrichment_wire import (
    enrich_agent_from_meta_wire,
)
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_runner_slots import refresh_runner_slot_context
from sase.ace.tui.widgets._agent_list_rendering import format_agent_option
from sase.ace.tui.widgets.prompt_panel._agent_display_parts import build_header_text
from sase.axe import run_agent_wait_markers, run_agent_wait_slots
from sase.axe.run_agent_wait_slot_state import (
    marker_queue_capacity_multiplier_state,
    marker_runner_condition_state,
)
from sase.core.agent_scan_wire import AgentArtifactRecordWire
from sase.core.runner_slots import (
    DEFAULT_WAIT_PRIORITY,
    load_or_refresh_runner_slot_scan,
    runner_capacity_snapshot,
    runner_slot_candidate_record,
)
from sase.core.runner_slots import _scan_cache

from tests._runner_slot_fixtures import artifact


def _render_agent_from_record(
    record: AgentArtifactRecordWire,
    *,
    name: str = "capacity-render",
) -> Agent:
    agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name=name,
        project_file="/tmp/project/project.sase",
        status="RUNNING",
        start_time=datetime(2026, 9, 13, 9, 10),
        raw_suffix=record.timestamp,
        artifacts_dir=record.artifact_dir,
        agent_name=name,
        pid=record.agent_meta.pid if record.agent_meta is not None else None,
    )
    enrich_agent_from_meta_wire(
        agent,
        record.agent_meta,
        record.waiting,
        record.pending_question,
    )
    return agent


def test_capacity_blocked_waiter_does_not_park_the_queue_behind_it(
    tmp_path: Path,
) -> None:
    drain_capacity = 1
    live_pid = os.getpid()
    artifact(
        tmp_path,
        "20260913090000",
        live_pid,
        run_started_at="2026-09-13T09:00:00+00:00",
    )
    drain = artifact(tmp_path, "20260913090001", live_pid)
    later = artifact(tmp_path, "20260913090002", live_pid)

    with (
        patch.object(
            run_agent_wait_slots,
            "_scan_runner_slot_records",
            side_effect=run_agent_wait_slots._collect_runner_slot_records,
        ),
        patch.object(run_agent_wait_slots, "is_process_alive", return_value=True),
        patch.object(run_agent_wait_slots, "get_max_running_agents", return_value=8),
        patch.object(
            run_agent_wait_markers,
            "update_agent_artifact_index_for_marker_mutation",
        ),
        patch.dict("os.environ", {"SASE_HOME": str(tmp_path / ".sase")}),
    ):
        drained, parked = run_agent_wait_slots._try_claim_runner_slot(
            artifacts_dir=str(drain),
            cl_name="cl",
            timestamp=drain.name,
            directive_threshold=drain_capacity,
            claim=lambda: "unexpected",
        )
        assert drained is None
        assert parked
        (scanned,) = [
            record.waiting
            for record in run_agent_wait_slots._collect_runner_slot_records()
            if record.artifact_dir == str(drain)
        ]
        assert scanned is not None
        assert scanned.queue_capacity == drain_capacity
        assert scanned.queue_capacity_explicit is True
        marker = json.loads((drain / "waiting.json").read_text())
        assert marker["queue_capacity"] == drain_capacity
        assert "wait_runners" not in marker

        started, parked = run_agent_wait_slots._try_claim_runner_slot(
            artifacts_dir=str(later),
            cl_name="cl",
            timestamp=later.name,
            directive_threshold=100,
            claim=lambda: "started",
        )

    assert started == "started"
    assert not parked
    assert not (later / "waiting.json").exists()


def test_canonical_only_metadata_survives_real_scan_without_waiting_marker(
    tmp_path: Path,
) -> None:
    running = artifact(
        tmp_path,
        "20260913091000",
        os.getpid(),
        queue_capacity=100,
        queue_capacity_explicit=True,
        queue_weight=2,
        queue_weight_explicit=True,
        run_started_at="2026-09-13T09:10:00+00:00",
    )
    with patch.dict("os.environ", {"SASE_HOME": str(tmp_path / ".sase")}):
        (scanned,) = [
            record
            for record in run_agent_wait_slots._collect_runner_slot_records()
            if record.artifact_dir == str(running)
        ]
    assert scanned.waiting is None
    assert scanned.agent_meta is not None
    assert scanned.agent_meta.queue_capacity == 100
    assert scanned.agent_meta.queue_capacity_explicit is True
    assert scanned.agent_meta.queue_weight == 2

    rendered = _render_agent_from_record(scanned)
    refresh_runner_slot_context([rendered], effective_limit=1.0)
    left, _, _ = format_agent_option(rendered, 0, is_selected=False)
    header, _ = build_header_text(rendered, cheap=True)
    assert "capacity-render w2 c100 (RUNNING)" in left.plain
    assert "Queue: holds 2 units · machine limit 1 · own limit 100\n" in header.plain


def test_index_rebuild_keeps_metadata_capacity_after_waiting_marker_removal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.core.agent_scan_facade import (
        default_agent_artifact_index_path,
        query_agent_artifact_index,
        rebuild_agent_artifact_index,
    )
    from sase.core.agent_scan_wire import AgentArtifactIndexQueryWire

    waiter = artifact(
        tmp_path,
        "20260913092000",
        201,
        queue_capacity=100,
        queue_capacity_explicit=True,
    )
    run_agent_wait_markers.write_waiting_marker(
        str(waiter),
        {
            "cl_name": "cl",
            "timestamp": waiter.name,
            **run_agent_wait_markers.queue_capacity_marker_fields(100, explicit=True),
            "slot_requested_at": "2026-09-13T09:20:00+00:00",
        },
    )
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    projects_root = tmp_path / ".sase" / "projects"
    index_path = default_agent_artifact_index_path()
    rebuild_agent_artifact_index(index_path, projects_root)
    run_agent_wait_markers.remove_waiting_marker(str(waiter))
    rebuild_agent_artifact_index(index_path, projects_root)
    snapshot = query_agent_artifact_index(
        index_path,
        projects_root,
        AgentArtifactIndexQueryWire(
            include_active=True,
            include_recent_completed=False,
            freshness="cached",
        ),
    )
    (indexed,) = [
        record for record in snapshot.records if record.artifact_dir == str(waiter)
    ]
    assert indexed.waiting is None
    assert indexed.agent_meta is not None
    assert indexed.agent_meta.queue_capacity == 100
    assert indexed.agent_meta.queue_capacity_explicit is True

    rendered = _render_agent_from_record(indexed, name="indexed-render")
    refresh_runner_slot_context([rendered], effective_limit=1.0)
    left, _, _ = format_agent_option(rendered, 0, is_selected=False)
    header, _ = build_header_text(rendered, cheap=True)
    assert "indexed-render c100 (RUNNING)" in left.plain
    assert "Queue: holds 1 of the machine's 1 unit · own limit 100\n" in header.plain


def test_capacity_blocked_head_then_high_budget_launch_uses_real_scan(
    tmp_path: Path,
) -> None:
    artifact(
        tmp_path,
        "20260913093000",
        os.getpid(),
        run_started_at="2026-09-13T09:30:00+00:00",
    )
    drain = artifact(tmp_path, "20260913093001", os.getpid())
    later = artifact(tmp_path, "20260913093002", os.getpid())

    with (
        patch.object(
            run_agent_wait_slots,
            "_scan_runner_slot_records",
            side_effect=run_agent_wait_slots._collect_runner_slot_records,
        ),
        patch.object(run_agent_wait_slots, "is_process_alive", return_value=True),
        patch.object(run_agent_wait_slots, "get_max_running_agents", return_value=1),
        patch.object(
            run_agent_wait_markers,
            "update_agent_artifact_index_for_marker_mutation",
        ),
        patch.dict("os.environ", {"SASE_HOME": str(tmp_path / ".sase")}),
    ):
        drained, parked = run_agent_wait_slots._try_claim_runner_slot(
            artifacts_dir=str(drain),
            cl_name="cl",
            timestamp=drain.name,
            directive_threshold=1,
            claim=lambda: "unexpected",
        )
        assert drained is None
        assert parked

        started, parked = run_agent_wait_slots._try_claim_runner_slot(
            artifacts_dir=str(later),
            cl_name="cl",
            timestamp=later.name,
            directive_threshold=100,
            claim=lambda: "started",
        )

    assert started == "started"
    assert not parked
    assert not (later / "waiting.json").exists()


def test_multiplier_blocked_waiter_does_not_park_the_queue_behind_it(
    tmp_path: Path,
) -> None:
    live_pid = os.getpid()
    artifact(
        tmp_path,
        "20260913094000",
        live_pid,
        queue_weight=20.0,
        queue_weight_explicit=True,
        run_started_at="2026-09-13T09:40:00+00:00",
    )
    half = artifact(
        tmp_path,
        "20260913094001",
        live_pid,
        queue_capacity_multiplier=0.5,
    )
    plain = artifact(tmp_path, "20260913094002", live_pid)

    with (
        patch.object(
            run_agent_wait_slots,
            "_scan_runner_slot_records",
            side_effect=run_agent_wait_slots._collect_runner_slot_records,
        ),
        patch.object(run_agent_wait_slots, "is_process_alive", return_value=True),
        patch.object(run_agent_wait_slots, "get_max_running_agents", return_value=32),
        patch.object(
            run_agent_wait_markers,
            "update_agent_artifact_index_for_marker_mutation",
        ),
        patch.dict("os.environ", {"SASE_HOME": str(tmp_path / ".sase")}),
    ):
        claimed, parked = run_agent_wait_slots._try_claim_runner_slot(
            artifacts_dir=str(half),
            cl_name="cl",
            timestamp=half.name,
            directive_threshold=None,
            directive_queue_capacity_multiplier=0.5,
            claim=lambda: "unexpected",
        )
        assert claimed is None
        assert parked is True

        scanned_records = run_agent_wait_slots._collect_runner_slot_records()
        (half_record,) = [
            record for record in scanned_records if record.artifact_dir == str(half)
        ]
        assert half_record.waiting is not None
        assert half_record.waiting.queue_capacity is None
        assert half_record.waiting.queue_capacity_multiplier == 0.5

        snapshot = runner_capacity_snapshot(
            scanned_records,
            lambda _record: True,
            effective_limit=32.0,
        )
        (half_waiter,) = [
            waiter
            for waiter in snapshot["waiters"]
            if waiter["artifact_dir"] == str(half)
        ]
        assert half_waiter["admission_limit"] == 16.0

        started, plain_parked = run_agent_wait_slots._try_claim_runner_slot(
            artifacts_dir=str(plain),
            cl_name="cl",
            timestamp=plain.name,
            directive_threshold=None,
            claim=lambda: "started",
        )

    assert started == "started"
    assert plain_parked is False
    assert not (plain / "waiting.json").exists()
    assert (half / "waiting.json").exists()


def _waiter_admission_limit(snapshot: dict[str, Any], artifact_dir: Path) -> float:
    (waiter,) = [
        entry
        for entry in snapshot["waiters"]
        if entry["artifact_dir"] == str(artifact_dir)
    ]
    return float(waiter["admission_limit"])


def _assert_readers_agree_on_admission_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    meta_fields: dict[str, object],
    waiting_fields: dict[str, object],
    launch_threshold: int | None,
    launch_multiplier: float | None,
    expected_limit: float,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    waiter_dir = artifact(tmp_path, "20260913095000", os.getpid(), **meta_fields)
    waiting_payload = {
        "slot_requested_at": "2026-09-13T09:50:00+00:00",
        **waiting_fields,
    }
    (waiter_dir / "waiting.json").write_text(json.dumps(waiting_payload))

    raw_waiting = json.loads((waiter_dir / "waiting.json").read_text())
    cand_cap, cand_explicit = marker_runner_condition_state(
        raw_waiting, launch_threshold
    )
    cand_mult = marker_queue_capacity_multiplier_state(
        raw_waiting, launch_multiplier, integer_capacity=cand_cap
    )
    candidate = runner_slot_candidate_record(
        artifacts_dir=str(waiter_dir),
        timestamp=waiter_dir.name,
        slot_requested_at=str(raw_waiting["slot_requested_at"]),
        queue_capacity=cand_cap,
        queue_capacity_explicit=cand_explicit,
        queue_capacity_multiplier=cand_mult,
        wait_priority=DEFAULT_WAIT_PRIORITY,
        queue_weight=1.0,
        queue_weight_explicit=False,
        eligible_since=None,
    )
    candidate_snapshot = runner_capacity_snapshot(
        [], lambda _record: True, effective_limit=32.0, candidate=candidate
    )

    cache_path = _scan_cache._runner_slot_scan_cache_path()
    _scan_cache._invalidate_parsed_scan_cache(cache_path)
    fresh_records = load_or_refresh_runner_slot_scan(
        run_agent_wait_slots._collect_runner_slot_records,
        max_age=60.0,
        now=1000.0,
        token="reader-parity",
    )
    assert cache_path.exists()

    _scan_cache._invalidate_parsed_scan_cache(cache_path)

    def _fail_if_rescanned() -> list[AgentArtifactRecordWire]:
        raise AssertionError("expected disk cache read, not a rescan")

    cached_records = load_or_refresh_runner_slot_scan(
        _fail_if_rescanned,
        max_age=60.0,
        now=1001.0,
        token="reader-parity",
    )

    fresh_snapshot = runner_capacity_snapshot(
        fresh_records, lambda _record: True, effective_limit=32.0
    )
    cached_snapshot = runner_capacity_snapshot(
        cached_records, lambda _record: True, effective_limit=32.0
    )

    assert _waiter_admission_limit(candidate_snapshot, waiter_dir) == expected_limit
    assert _waiter_admission_limit(fresh_snapshot, waiter_dir) == expected_limit
    assert _waiter_admission_limit(cached_snapshot, waiter_dir) == expected_limit


@pytest.mark.parametrize(
    (
        "meta_fields",
        "waiting_fields",
        "launch_threshold",
        "launch_multiplier",
        "expected",
    ),
    [
        pytest.param(
            {},
            {"queue_capacity": 0, "queue_capacity_explicit": False},
            None,
            None,
            32.0,
            id="default",
        ),
        pytest.param(
            {"queue_capacity": 3, "queue_capacity_explicit": True},
            {"queue_capacity": 3, "queue_capacity_explicit": True},
            3,
            None,
            3.0,
            id="int-3",
        ),
        pytest.param(
            {"queue_capacity_multiplier": 0.5},
            {"queue_capacity_multiplier": 0.5},
            None,
            0.5,
            16.0,
            id="mult-0.5x",
        ),
        pytest.param(
            {"queue_capacity_multiplier": 1.5},
            {"queue_capacity_multiplier": 1.5},
            None,
            1.5,
            48.0,
            id="mult-1.5x",
        ),
        pytest.param(
            {"queue_capacity": 3, "queue_capacity_explicit": True},
            {"queue_capacity_multiplier": 0.5},
            3,
            None,
            16.0,
            id="edited-3-to-0.5x",
        ),
    ],
)
def test_every_reader_agrees_on_waiter_admission_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    meta_fields: dict[str, object],
    waiting_fields: dict[str, object],
    launch_threshold: int | None,
    launch_multiplier: float | None,
    expected: float,
) -> None:
    _assert_readers_agree_on_admission_limit(
        tmp_path,
        monkeypatch,
        meta_fields=meta_fields,
        waiting_fields=waiting_fields,
        launch_threshold=launch_threshold,
        launch_multiplier=launch_multiplier,
        expected_limit=expected,
    )


@pytest.mark.parametrize(
    ("meta_fields", "waiting_fields", "expected"),
    [
        pytest.param(
            {"queue_capacity": 3, "queue_capacity_explicit": True},
            {},
            3.0,
            id="canonical-empty",
        ),
        pytest.param(
            {"queue_capacity": 3, "queue_capacity_explicit": True},
            {"queue_capacity": 0, "queue_capacity_explicit": False},
            3.0,
            id="canonical-implicit-zero",
        ),
        pytest.param(
            {"queue_capacity": 3, "queue_capacity_explicit": True},
            {"queue_capacity": 0, "queue_capacity_explicit": True},
            1.0,
            id="canonical-explicit-zero",
        ),
        pytest.param(
            {"wait_runners": 3, "wait_runners_explicit": True},
            {},
            3.0,
            id="legacy-empty",
        ),
        pytest.param(
            {"wait_runners": 3, "wait_runners_explicit": True},
            {"wait_runners": 0, "wait_runners_explicit": False},
            3.0,
            id="legacy-implicit-zero",
        ),
        pytest.param(
            {"wait_runners": 3, "wait_runners_explicit": True},
            {"wait_runners": 0, "wait_runners_explicit": True},
            1.0,
            id="legacy-explicit-zero",
        ),
    ],
)
def test_slot_marker_fallback_and_explicit_zero_agree_across_readers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    meta_fields: dict[str, object],
    waiting_fields: dict[str, object],
    expected: float,
) -> None:
    _assert_readers_agree_on_admission_limit(
        tmp_path,
        monkeypatch,
        meta_fields=meta_fields,
        waiting_fields=waiting_fields,
        launch_threshold=3,
        launch_multiplier=None,
        expected_limit=expected,
    )
