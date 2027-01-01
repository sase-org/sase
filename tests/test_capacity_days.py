"""Tests for recording each day's capacity: intervals, days, and their file."""

from __future__ import annotations

import json
import stat
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pytest

import sase.core.time as sase_time
import sase.telemetry._config as telemetry_config
from sase.axe.capacity_calendar import local_day
from sase.axe.capacity_days import CapacityDayRecorder, new_capacity_day_recorder
from sase.axe.capacity_intervals import LIMIT_METRIC, MEASURED_METRIC, USED_METRIC
from sase.axe.capacity_publisher import MachineCapacityPublisher
from sase.axe.capacity_queue_waits import QueueWaits
from sase.telemetry._config import _RetentionConfig, _TelemetryConfig
from sase.telemetry.intervals import counter_total, record_counter_deltas
from tests._capacity_days_helpers import index_runs, save_start
from tests._runner_slots_helpers import _record
from tests.test_machine_capacity_report import _report_from_records, _screenshot_records

NEW_YORK = ZoneInfo("America/New_York")
_RECORD = "sase.axe.capacity_intervals.record_counter_deltas"


def _at(text: str, zone: ZoneInfo = NEW_YORK) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=zone).timestamp()


class Machine:
    """A scheduler's recorder, with clocks that the test moves."""

    def __init__(self, tmp_path: Path, start: str) -> None:
        self.path = tmp_path / "machine_capacity_days.json"
        self.waits = QueueWaits(tmp_path / "waits.sqlite")
        self.now = _at(start)
        self.monotonic = 1_000.0
        self.logs: list[str] = []
        self.restart()

    def restart(self) -> None:
        """Lose everything that only the process knew."""
        self.recorder = CapacityDayRecorder(
            log_fn=self.logs.append,
            path=self.path,
            queue_waits=self.waits,
            now_fn=lambda: self.now,
        )

    def sleep_until(self, text: str) -> None:
        moment = _at(text)
        self.monotonic += moment - self.now
        self.now = moment

    def advance(self, seconds: float, *, monotonic: float | None = None) -> None:
        self.now += seconds
        self.monotonic += seconds if monotonic is None else monotonic

    def read(self, used: float = 10.0, limit: float = 40.0) -> None:
        self.recorder.observe(used, limit, unix=self.now, monotonic=self.monotonic)

    def run(
        self, seconds: float, *, used: float = 10.0, limit: float = 40.0, step: int = 15
    ) -> None:
        """Take readings every *step* seconds, the first one now."""
        self.read(used, limit)
        for _ in range(int(seconds / step)):
            self.advance(step)
            self.read(used, limit)

    def days(self) -> dict[str, dict[str, Any]]:
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        return {day["day"]: day for day in payload["days"]}


@pytest.fixture(autouse=True)
def _environment(tmp_path: Path) -> Iterator[None]:
    """Use New York time, a store of our own, and no runs."""
    zone, config = sase_time._cached_timezone, telemetry_config._cached_config
    sase_time._cached_timezone = NEW_YORK
    telemetry_config._cached_config = _TelemetryConfig(
        store_path=tmp_path / "metrics.sqlite"
    )
    with index_runs([]):
        yield
    sase_time._cached_timezone = zone
    telemetry_config._cached_config = config


def _stored(day: str) -> tuple[float, float, float]:
    span = local_day(datetime.fromisoformat(day).date())
    measured, used, limit = (
        counter_total(metric, start=span.start, end=span.end)
        for metric in (MEASURED_METRIC, USED_METRIC, LIMIT_METRIC)
    )
    return measured, used, limit


# --- intervals ---


def test_each_reading_counts_until_the_next_one(tmp_path: Path) -> None:
    machine = Machine(tmp_path, "2026-12-30T10:00:00")
    machine.read(used=10, limit=40)
    machine.advance(15)
    machine.read(used=20, limit=60)  # The limit changes too.
    machine.advance(15)
    machine.read(used=0, limit=60)
    machine.advance(15)
    machine.read(used=0, limit=60)  # Unchanged and idle still counts.
    assert machine.recorder.save()
    assert _stored("2026-12-30") == (45, 10 * 15 + 20 * 15, 40 * 15 + 60 * 30)


def test_an_interval_is_split_at_midnight(tmp_path: Path) -> None:
    machine = Machine(tmp_path, "2026-12-30T23:59:55")
    machine.run(15, used=2, limit=4)
    assert machine.recorder.save()
    assert _stored("2026-12-30") == (5, 10, 20)
    assert _stored("2026-12-31") == (10, 20, 40)


@pytest.mark.parametrize(
    ("unix", "monotonic"),
    [
        pytest.param(100, 15, id="asleep, which the monotonic clock misses"),
        pytest.param(15, 100, id="the wall clock was set back a little"),
        pytest.param(-30, 15, id="the wall clock went backwards"),
        pytest.param(15, -5, id="the monotonic clock went backwards"),
        pytest.param(121, 121, id="too long a gap"),
    ],
)
def test_a_broken_pair_counts_nothing(
    tmp_path: Path, unix: float, monotonic: float
) -> None:
    machine = Machine(tmp_path, "2026-12-30T10:00:00")
    machine.read()
    machine.advance(unix, monotonic=monotonic)
    machine.read()
    assert machine.recorder.save()
    assert _stored("2026-12-30")[0] == 0
    # The reading after the break starts a new pair.
    machine.advance(15)
    machine.read()
    assert machine.recorder.save()
    assert _stored("2026-12-30")[0] == 15


def test_a_gap_or_a_useless_limit_breaks_the_pair(tmp_path: Path) -> None:
    machine = Machine(tmp_path, "2026-12-30T10:00:00")
    machine.read()
    machine.advance(15)
    machine.recorder.observe_gap(unix=machine.now)
    machine.advance(15)
    machine.read(limit=0)
    machine.advance(15)
    machine.read()
    assert machine.recorder.save()
    assert _stored("2026-12-30")[0] == 0


def test_no_second_counts_twice_after_a_clock_rollback_and_restart(
    tmp_path: Path,
) -> None:
    machine = Machine(tmp_path, "2026-12-30T10:00:00")
    machine.run(60)
    assert machine.recorder.save()
    machine.advance(-30, monotonic=0)
    machine.run(60)
    assert machine.recorder.save()
    assert _stored("2026-12-30")[0] == 90

    machine.restart()
    machine.advance(-45, monotonic=0)
    machine.run(60)
    assert machine.recorder.save()
    assert _stored("2026-12-30")[0] == 105


def test_a_restart_before_a_save_loses_only_what_was_not_saved(tmp_path: Path) -> None:
    machine = Machine(tmp_path, "2026-12-30T10:00:00")
    machine.run(60, used=8)
    assert machine.recorder.save()
    machine.run(30, used=8)
    machine.restart()
    machine.advance(20)
    machine.run(45, used=8)
    assert machine.recorder.save()
    assert _stored("2026-12-30") == (105, 8 * 105, 40 * 105)


@pytest.mark.parametrize("committed", [True, False])
def test_an_uncertain_save_is_never_counted_twice(
    tmp_path: Path, committed: bool
) -> None:
    machine = Machine(tmp_path, "2026-12-30T10:00:00")
    machine.run(15)
    assert machine.recorder.save()

    def fail(pieces: Any, *, source: str) -> None:
        if committed:
            record_counter_deltas(pieces, source=source)
        raise RuntimeError("database is locked")

    machine.advance(15)
    machine.read()
    with patch(_RECORD, side_effect=fail) as record:
        assert not machine.recorder.save()
        machine.advance(15)
        machine.read()
        if not committed:
            assert not machine.recorder.save()
            assert record.call_count == 2
    assert machine.recorder.save()
    assert _stored("2026-12-30") == (45, 450, 1800)
    assert machine.logs == [
        "[sase] saving capacity intervals failed: RuntimeError: database is locked",
        "[sase] saving capacity intervals works again",
    ]


def test_all_retention_tiers_give_the_same_totals(tmp_path: Path) -> None:
    machine = Machine(tmp_path, "2026-12-30T22:00:20")
    machine.run(4 * 3600, used=3, limit=4, step=90)
    assert machine.recorder.save()
    raw = _stored("2026-12-30"), _stored("2026-12-31")
    assert raw == ((7180, 21540, 28720), (7220, 21660, 28880))

    for raw_seconds, rollup_5m_seconds in ((0, 10**8), (0, 0)):
        telemetry_config._cached_config = _TelemetryConfig(
            store_path=tmp_path / "metrics.sqlite",
            retention=_RetentionConfig(raw_seconds, rollup_5m_seconds, 10**9),
        )
        # Any write folds what is older than the retention.
        with patch("sase.telemetry.intervals.time.time", return_value=machine.now + 1):
            record_counter_deltas(
                [(int(machine.now), {"sase_capacity_other_total": 1})], source="test"
            )
        assert (_stored("2026-12-30"), _stored("2026-12-31")) == raw


# --- days ---


def test_today_is_published_unfinished_in_a_private_file(tmp_path: Path) -> None:
    machine = Machine(tmp_path, "2026-12-30T10:00:00")
    machine.run(600, used=26, limit=40, step=60)
    assert machine.recorder.publish()
    assert stat.S_IMODE(machine.path.stat().st_mode) == 0o600
    assert json.loads(machine.path.read_text(encoding="utf-8")) == {
        "schema_version": 1,
        "computed_at": machine.now,
        "timezone": "America/New_York",
        "days": [
            {
                "day": "2026-12-30",
                "finished": False,
                "day_seconds": 86400,
                "measured_seconds": 600.0,
                "used_unit_seconds": 15600.0,
                "limit_unit_seconds": 24000.0,
                "queued": 0,
                "queue_wait_seconds": 0.0,
            }
        ],
    }


def test_a_day_finishes_only_after_its_last_interval_is_saved(tmp_path: Path) -> None:
    machine = Machine(tmp_path, "2026-12-30T23:58:55")
    machine.run(60)
    machine.advance(75)  # 00:01:10, but no tick has closed the last interval yet.
    assert machine.recorder.publish()
    assert not machine.days()["2026-12-30"]["finished"]

    machine.read()
    with patch(_RECORD, side_effect=RuntimeError("locked")):
        machine.recorder.publish()
    assert not machine.days()["2026-12-30"]["finished"]

    assert machine.recorder.publish()
    days = machine.days()
    assert days["2026-12-30"]["finished"]
    assert days["2026-12-30"]["measured_seconds"] == 65
    assert not days["2026-12-31"]["finished"]
    assert days["2026-12-31"]["measured_seconds"] == 70


@pytest.mark.parametrize(
    ("day", "seconds"), [("2026-03-08", 82800), ("2026-11-01", 90000)]
)
def test_clock_change_days_are_measured_in_full(
    tmp_path: Path, day: str, seconds: int
) -> None:
    machine = Machine(tmp_path, f"{day}T00:00:00")
    with patch("sase.axe.capacity_intervals._MAX_GAP_SECONDS", 1800):
        machine.run(seconds + 1800, step=1800)
    assert machine.recorder.publish()
    recorded = machine.days()[day]
    assert recorded["finished"]
    assert recorded["day_seconds"] == seconds
    assert recorded["measured_seconds"] == seconds
    assert recorded["used_unit_seconds"] == 10 * seconds


def test_days_from_before_two_days_off_are_finished_after_a_start(
    tmp_path: Path,
) -> None:
    machine = Machine(tmp_path, "2026-12-27T10:00:00")
    machine.run(600, step=60)
    assert machine.recorder.save()  # Saved, but the machine stops before a publish.
    machine.restart()
    machine.sleep_until("2026-12-30T09:00:00")
    machine.run(30)
    assert machine.recorder.publish()
    days = machine.days()
    assert list(days) == ["2026-12-27", "2026-12-30"]
    assert days["2026-12-27"]["finished"]


def test_a_lost_file_is_rebuilt_from_what_is_retained(tmp_path: Path) -> None:
    machine = Machine(tmp_path, "2026-12-29T10:00:00")
    machine.run(600, step=60)
    machine.sleep_until("2026-12-30T10:00:00")
    machine.run(600, step=60)
    assert machine.recorder.publish()
    before = machine.days()
    assert before["2026-12-29"]["finished"]
    machine.path.write_text("{", encoding="utf-8")
    assert machine.recorder.publish()
    assert machine.days() == before


def test_a_rebuild_goes_on_after_a_failed_recovery(tmp_path: Path) -> None:
    machine = Machine(tmp_path, "2026-12-27T10:00:00")
    machine.run(60)
    machine.sleep_until("2026-12-30T10:00:00")
    machine.run(60)
    assert machine.recorder.publish()
    before = machine.days()
    assert list(before) == ["2026-12-27", "2026-12-30"]
    machine.path.unlink()
    # The index lost its older span too, and cannot be filled yet.
    machine.waits.discard()
    machine.waits.recover(local_day(date(2026, 12, 30)).start, now=machine.now)
    with patch(
        "sase.core.agent_scan_facade.load_agent_artifact_index_projection",
        side_effect=RuntimeError("busy"),
    ):
        machine.recorder.publish()
    assert list(machine.days()) == ["2026-12-30"]
    assert machine.recorder.publish()
    assert machine.days() == before


def test_a_finished_day_survives_a_store_that_lost_it(tmp_path: Path) -> None:
    machine = Machine(tmp_path, "2026-12-29T10:00:00")
    machine.run(600, step=60)
    machine.sleep_until("2026-12-30T10:00:00")
    machine.run(600, step=60)
    assert machine.recorder.publish()
    before = machine.days()["2026-12-29"]
    (tmp_path / "metrics.sqlite").unlink()
    machine.restart()
    machine.run(60)
    assert machine.recorder.publish()
    assert machine.days()["2026-12-29"] == before


def test_a_new_zone_recounts_the_days_instead_of_relabeling_them(
    tmp_path: Path,
) -> None:
    machine = Machine(tmp_path, "2026-12-29T21:30:00")
    machine.run(3600, step=100)
    machine.sleep_until("2026-12-30T10:00:00")
    machine.run(30)
    assert machine.recorder.publish()
    assert machine.days()["2026-12-29"]["measured_seconds"] == 3600

    sase_time._cached_timezone = ZoneInfo("America/Sao_Paulo")  # Two hours ahead.
    machine.restart()
    machine.advance(15)
    machine.run(30)
    assert machine.recorder.publish()
    days = machine.days()
    assert days["2026-12-29"]["measured_seconds"] == 1800
    assert days["2026-12-30"]["measured_seconds"] == 1800 + 60


def test_hourly_rows_never_split_a_half_hour_zone(tmp_path: Path) -> None:
    sase_time._cached_timezone = ZoneInfo("Asia/Kolkata")
    machine = Machine(tmp_path, "2026-12-30T10:00:00")
    machine.run(600, step=60)
    assert machine.recorder.publish()
    assert len(machine.days()) == 1
    machine.path.unlink()
    machine.sleep_until("2027-02-05T10:00:00")
    machine.run(30)
    assert machine.recorder.publish()
    # Too old to tell exactly, so it stays out.
    assert list(machine.days()) == ["2027-02-05"]


def test_the_file_holds_at_most_62_days(tmp_path: Path) -> None:
    machine = Machine(tmp_path, "2026-10-01T12:00:00")
    for _ in range(70):
        machine.run(30)
        machine.recorder.save()
        machine.advance(86400 - 30)
    machine.run(30)
    assert machine.recorder.publish()
    days = list(machine.days())
    assert len(days) == 62
    assert days[-1] == "2026-12-10"


# --- queue waits in days ---


def test_a_day_counts_the_waits_of_the_runs_that_started_on_it(tmp_path: Path) -> None:
    runs = [
        save_start(tmp_path, "a", _at("2026-12-30T00:00:00"), 60.0),
        save_start(tmp_path, "b", _at("2026-12-30T23:59:59"), 90_000.5),
        save_start(tmp_path, "c", _at("2026-12-30T12:00:00"), 59.999),
        save_start(tmp_path, "d", _at("2026-12-31T00:00:00"), 7_200.0),
    ]
    machine = Machine(tmp_path, "2026-12-30T10:00:00")
    with index_runs(runs):
        machine.run(600, step=60)
        machine.sleep_until("2026-12-31T10:00:00")
        machine.run(600, step=60)
        assert machine.recorder.publish()
    days = machine.days()
    assert days["2026-12-30"]["queued"] == 2
    assert days["2026-12-30"]["queue_wait_seconds"] == 90_060.5
    assert days["2026-12-31"]["queued"] == 1


def test_a_failed_recovery_leaves_the_day_open_and_never_says_zero(
    tmp_path: Path,
) -> None:
    machine = Machine(tmp_path, "2026-12-30T10:00:00")
    machine.run(600, step=60)
    broken = patch(
        "sase.core.agent_scan_facade.load_agent_artifact_index_projection",
        side_effect=RuntimeError("busy"),
    )
    with broken:
        machine.recorder.publish()
        assert machine.days() == {}
    assert machine.recorder.publish()
    assert machine.days()["2026-12-30"]["queued"] == 0

    late = save_start(tmp_path, "late", _at("2026-12-30T20:00:00"), 300.0)
    machine.sleep_until("2026-12-31T10:00:00")
    machine.run(60)
    with broken:
        machine.recorder.publish()
        assert not machine.days()["2026-12-30"]["finished"]
    with index_runs([late]):
        assert machine.recorder.publish()
    assert machine.days()["2026-12-30"]["finished"]
    assert machine.days()["2026-12-30"]["queued"] == 1


def test_a_damaged_queue_wait_index_is_replaced(tmp_path: Path) -> None:
    run = save_start(tmp_path, "a", _at("2026-12-30T10:05:00"), 120.0)
    machine = Machine(tmp_path, "2026-12-30T10:00:00")
    (tmp_path / "waits.sqlite").write_bytes(b"not a database" * 100)
    machine.run(600, step=60)
    with index_runs([run]):
        machine.recorder.publish()
        assert machine.recorder.publish()
    assert machine.days()["2026-12-30"]["queued"] == 1


# --- the scheduler's hooks ---


def test_disabled_telemetry_records_nothing(tmp_path: Path) -> None:
    telemetry_config._cached_config = _TelemetryConfig(
        enabled=False, store_path=tmp_path / "metrics.sqlite"
    )
    assert new_capacity_day_recorder(lambda _message: None) is None


def test_stop_saves_the_queued_intervals(tmp_path: Path) -> None:
    machine = Machine(tmp_path, "2026-12-30T10:00:00")
    machine.recorder.start()
    machine.run(60)
    machine.recorder.stop()
    assert _stored("2026-12-30")[0] == 60


class _Observer:
    def __init__(self) -> None:
        self.seen: list[Any] = []

    def observe(self, used: float, limit: float, **_clocks: float) -> None:
        self.seen.append((used, limit))

    def observe_gap(self, *, unix: float) -> None:
        self.seen.append(None)


def test_the_publisher_hands_over_every_reading_and_every_gap(tmp_path: Path) -> None:
    good = _report_from_records(
        _screenshot_records(), now=1.0, configured=8, override=None
    )
    bad = _record("/bad", run_started=True)
    assert bad.agent_meta is not None
    object.__setattr__(bad.agent_meta, "queue_weight_invalid", True)
    blocked = _report_from_records([bad], now=1.0, configured=8, override=None)
    reports: list[Any] = [good, good, blocked, RuntimeError("scan"), good]
    swap_live = [False]

    def report(**_options: Any) -> Any:
        found = reports.pop(0)
        if isinstance(found, Exception):
            raise found
        return found

    observer = _Observer()
    publisher = MachineCapacityPublisher(
        path=tmp_path / "machine_capacity.json",
        report_fn=report,
        swap_live_fn=lambda: swap_live[0],
        log_fn=lambda _message: None,
        day_recorder=observer,  # type: ignore[arg-type]
    )
    publisher.publish_once()
    # A live file that cannot be written does not undo the reading.
    with patch(
        "sase.axe.capacity_publisher.write_machine_capacity_file",
        side_effect=OSError("disk full"),
    ):
        assert publisher.publish_once() is False
    publisher.publish_once()
    publisher.publish_once()
    swap_live[0] = True
    publisher.publish_once()
    swap_live[0] = False
    publisher.publish_once()
    assert observer.seen == [(5.0, 8.0), (5.0, 8.0), None, None, None, (5.0, 8.0)]
