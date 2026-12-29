"""Tests for Contract A machine capacity projection, atomic writer, and publisher."""

from __future__ import annotations

import json
import os
import stat
import threading
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.axe.capacity_publisher import (
    CAPACITY_PUBLISH_INITIAL_DELAY_SECONDS,
    CAPACITY_PUBLISH_INTERVAL_SECONDS,
    CAPACITY_PUBLISH_RESCAN_INTERVAL_SECONDS,
    MachineCapacityPublisher,
)
from sase.core.runner_slots import (
    MACHINE_CAPACITY_SCHEMA_VERSION,
    capacity_view,
    default_agent_room,
    machine_capacity_file_path,
    machine_capacity_file_payload,
    write_machine_capacity_file,
)
from tests._runner_slots_helpers import _record
from tests.test_capacity_view import _NOW, _set, _waiter
from tests.test_machine_capacity_report import _report_from_records, _screenshot_records


def test_default_agent_room_handles_float_tolerance_and_negative_free() -> None:
    assert default_agent_room(2.9999999999) == 3
    assert default_agent_room(0.9999999999) == 1
    assert default_agent_room(0.75) == 0
    assert default_agent_room(0.0) == 0
    assert default_agent_room(-1.5) == 0
    assert default_agent_room(float("nan")) == 0
    assert default_agent_room(float("inf")) == 0


def test_payload_maps_every_verdict_tone() -> None:
    # ok (including float tolerance 2.9999999999 -> 3)
    ok_report = _set(
        _report_from_records(
            [*_screenshot_records(), _waiter("/w1", weight=20.0, budget=8)],
            now=_NOW,
            configured=8,
            override=None,
        ),
        occupied_capacity=5.0000000001,
        effective_limit=8.0,
        over_limit=False,
    )
    ok_view = capacity_view(ok_report, now=_NOW)
    ok_payload = machine_capacity_file_payload(ok_report, ok_view)
    assert ok_payload == {
        "schema_version": MACHINE_CAPACITY_SCHEMA_VERSION,
        "computed_at": _NOW,
        "state": "ok",
        "used": 5.0000000001,
        "limit": 8.0,
        "free": pytest.approx(2.9999999999),
        "room": 3,
        "queued": 1,
        "summary": "3 units free — room for 3 more default-weight agents",
        "warnings": [],
    }
    assert type(ok_payload["room"]) is int
    assert type(ok_payload["queued"]) is int
    assert ok_view.verdict is not None
    assert ok_payload["state"] == ok_view.verdict.tone
    assert ok_payload["summary"] == ok_view.verdict.title

    # tight
    tight_report = _set(
        _report_from_records(
            _screenshot_records(), now=_NOW, configured=5, override=None
        ),
        occupied_capacity=4.25,
        effective_limit=5.0,
        over_limit=False,
    )
    tight_payload = machine_capacity_file_payload(tight_report)
    assert tight_payload == {
        "schema_version": 1,
        "computed_at": _NOW,
        "state": "tight",
        "used": 4.25,
        "limit": 5.0,
        "free": 0.75,
        "room": 0,
        "queued": 0,
        "summary": "0.75 unit free — a default-weight agent would queue",
        "warnings": [],
    }

    # full (including negative float dust within over-limit tolerance)
    full_report = _set(
        _report_from_records(
            _screenshot_records(), now=_NOW, configured=5, override=None
        ),
        occupied_capacity=5.0 + 1e-12,
        effective_limit=5.0,
        over_limit=False,
    )
    full_payload = machine_capacity_file_payload(full_report)
    assert full_payload == {
        "schema_version": 1,
        "computed_at": _NOW,
        "state": "full",
        "used": 5.0 + 1e-12,
        "limit": 5.0,
        "free": 0.0,
        "room": 0,
        "queued": 0,
        "summary": "Full — all 5 units in use",
        "warnings": [],
    }

    # over (negative free, room stays 0)
    over_report = _set(
        _report_from_records(
            _screenshot_records(), now=_NOW, configured=5, override=None
        ),
        occupied_capacity=6.5,
        effective_limit=5.0,
        over_limit=True,
    )
    over_payload = machine_capacity_file_payload(over_report)
    assert over_payload == {
        "schema_version": 1,
        "computed_at": _NOW,
        "state": "over",
        "used": 6.5,
        "limit": 5.0,
        "free": -1.5,
        "room": 0,
        "queued": 0,
        "summary": "Over budget by 1.5 — no new work starts until load drops",
        "warnings": [],
    }

    # blocked (invalid accounting -> null free and null room)
    bad = _record("/bad", run_started=True)
    assert bad.agent_meta is not None
    object.__setattr__(bad.agent_meta, "queue_weight_invalid", True)
    blocked_report = _report_from_records(
        [*_screenshot_records(), bad], now=_NOW, configured=8, override=None
    )
    blocked_payload = machine_capacity_file_payload(blocked_report)
    assert blocked_payload == {
        "schema_version": 1,
        "computed_at": _NOW,
        "state": "blocked",
        "used": 5.0,
        "limit": 8.0,
        "free": None,
        "room": None,
        "queued": 0,
        "summary": "Admission blocked — capacity accounting is invalid",
        "warnings": [],
    }

    # unknown (accounting unavailable -> null free and null room)
    unknown_report = _set(
        _report_from_records(
            _screenshot_records(), now=_NOW, configured=8, override=None
        ),
        accounting_available=False,
        accounting=(),
    )
    unknown_payload = machine_capacity_file_payload(unknown_report)
    assert unknown_payload == {
        "schema_version": 1,
        "computed_at": _NOW,
        "state": "unknown",
        "used": 5.0,
        "limit": 8.0,
        "free": None,
        "room": None,
        "queued": 0,
        "summary": "Holder accounting unavailable — totals only",
        "warnings": [],
    }


def test_write_machine_capacity_file_is_private_and_atomic(tmp_path: Path) -> None:
    target = tmp_path / "machine_capacity.json"
    initial = {"schema_version": 1, "computed_at": 1.0, "state": "ok"}
    updated = {"schema_version": 1, "computed_at": 2.0, "state": "tight"}
    assert write_machine_capacity_file(initial, path=target) is True
    assert stat.S_IMODE(target.stat().st_mode) == 0o600

    real_replace = os.replace
    replaced_sources: list[Path] = []

    def inspect_then_replace(src: Path, dst: Path) -> None:
        src_path = Path(src)
        replaced_sources.append(src_path)
        assert stat.S_IMODE(src_path.stat().st_mode) == 0o600
        assert json.loads(src_path.read_text(encoding="utf-8")) == updated
        assert json.loads(target.read_text(encoding="utf-8")) == initial
        real_replace(src, dst)

    with patch(
        "sase.core.runner_slots._capacity_file.os.replace",
        side_effect=inspect_then_replace,
    ):
        assert write_machine_capacity_file(updated, path=target) is True

    assert len(replaced_sources) == 1
    assert json.loads(target.read_text(encoding="utf-8")) == updated
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert list(tmp_path.glob(".*.tmp")) == []


def test_write_machine_capacity_file_respects_test_state_write_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "account_home"
    real_target = fake_home / ".sase" / "machine_capacity.json"
    monkeypatch.setattr("sase.core.state_write_guard._warned_refusals", set())
    monkeypatch.setattr("sase.core.state_write_guard._account_home", lambda: fake_home)

    wrote = write_machine_capacity_file({"schema_version": 1}, path=real_target)

    assert wrote is False
    assert not real_target.exists()


def test_machine_capacity_file_path_uses_sase_home(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    custom_home = tmp_path / "custom_sase_home"
    monkeypatch.setenv("SASE_HOME", str(custom_home))
    assert machine_capacity_file_path() == custom_home / "machine_capacity.json"


def test_publisher_defaults_match_contract() -> None:
    assert CAPACITY_PUBLISH_INITIAL_DELAY_SECONDS == 2.0
    assert CAPACITY_PUBLISH_INTERVAL_SECONDS == 15.0
    assert CAPACITY_PUBLISH_RESCAN_INTERVAL_SECONDS == 30.0


def test_publisher_error_streak_logs_first_and_recovery_and_continues(
    tmp_path: Path,
) -> None:
    target = tmp_path / "machine_capacity.json"
    logs: list[str] = []
    calls: list[float] = []
    report = _report_from_records(
        _screenshot_records(), now=_NOW, configured=8, override=None
    )

    def flaky_report(*, rescan_interval_seconds: float) -> Any:
        calls.append(rescan_interval_seconds)
        if len(calls) <= 2:
            raise RuntimeError(f"boom #{len(calls)}")
        return report

    publisher = MachineCapacityPublisher(
        path=target,
        report_fn=flaky_report,
        swap_live_fn=lambda: False,
        log_fn=logs.append,
    )

    assert publisher.publish_once() is False
    assert publisher.publish_once() is False
    assert not target.exists()
    assert len(logs) == 1
    assert "boom #1" in logs[0]

    assert publisher.publish_once() is True
    assert target.exists()
    assert json.loads(target.read_text(encoding="utf-8"))["room"] == 3
    assert len(logs) == 2
    assert "recovered after 2 failed ticks" in logs[1]
    assert calls == [30.0, 30.0, 30.0]

    # A second healthy tick adds no recovery noise.
    assert publisher.publish_once() is True
    assert len(logs) == 2


def test_publisher_skips_tick_while_code_swap_writer_is_live(tmp_path: Path) -> None:
    target = tmp_path / "machine_capacity.json"
    swap_live = [True]
    report_calls = 0
    report = _report_from_records(
        _screenshot_records(), now=_NOW, configured=8, override=None
    )

    def build_report(*, rescan_interval_seconds: float) -> Any:
        del rescan_interval_seconds
        nonlocal report_calls
        report_calls += 1
        return report

    publisher = MachineCapacityPublisher(
        path=target,
        report_fn=build_report,
        swap_live_fn=lambda: swap_live[0],
        log_fn=lambda _msg: None,
    )

    assert publisher.publish_once() is False
    assert report_calls == 0
    assert not target.exists()

    swap_live[0] = False
    assert publisher.publish_once() is True
    assert report_calls == 1
    assert target.exists()


def test_publisher_background_loop_publishes_even_when_unchanged_and_leaves_file_on_stop(
    tmp_path: Path,
) -> None:
    target = tmp_path / "machine_capacity.json"
    timestamps = iter([1000.0, 1015.0, 1030.0, 1045.0])
    second_write_done = threading.Event()
    written_timestamps: list[float] = []

    def build_report(*, rescan_interval_seconds: float) -> Any:
        assert rescan_interval_seconds == 30.0
        ts = next(timestamps, 1060.0)
        return _report_from_records(
            _screenshot_records(), now=ts, configured=8, override=None
        )

    real_write = write_machine_capacity_file

    def record_write(payload: Any, *, path: Path | None = None) -> bool:
        wrote = real_write(payload, path=path)
        if wrote:
            written_timestamps.append(float(payload["computed_at"]))
            if len(written_timestamps) >= 2:
                second_write_done.set()
        return wrote

    publisher = MachineCapacityPublisher(
        initial_delay_seconds=0.0,
        interval_seconds=0.02,
        path=target,
        report_fn=build_report,
        swap_live_fn=lambda: False,
        log_fn=lambda _msg: None,
    )
    with patch(
        "sase.axe.capacity_publisher.write_machine_capacity_file",
        side_effect=record_write,
    ):
        publisher.start()
        try:
            assert second_write_done.wait(timeout=2.0)
        finally:
            publisher.stop()

    assert target.exists()
    assert written_timestamps[:2] == [1000.0, 1015.0]
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["computed_at"] >= 1015.0
    assert data["state"] == "ok"
    assert data["room"] == 3


def test_publisher_shutdown_does_not_wait_for_in_flight_rescan(tmp_path: Path) -> None:
    target = tmp_path / "machine_capacity.json"
    rescan_started = threading.Event()
    allow_rescan = threading.Event()
    report = _report_from_records(
        _screenshot_records(), now=_NOW, configured=8, override=None
    )

    def blocking_report(*, rescan_interval_seconds: float) -> Any:
        del rescan_interval_seconds
        rescan_started.set()
        allow_rescan.wait(timeout=5.0)
        return report

    publisher = MachineCapacityPublisher(
        initial_delay_seconds=0.0,
        interval_seconds=15.0,
        path=target,
        report_fn=blocking_report,
        swap_live_fn=lambda: False,
        log_fn=lambda _msg: None,
    )
    publisher.start()
    try:
        assert rescan_started.wait(timeout=2.0)
        started_stop = time.monotonic()
        publisher.stop()
        stop_elapsed = time.monotonic() - started_stop
        assert stop_elapsed < 0.2
    finally:
        allow_rescan.set()
        if publisher._thread is not None:  # noqa: SLF001
            publisher._thread.join(timeout=2.0)  # noqa: SLF001

    assert not target.exists()
