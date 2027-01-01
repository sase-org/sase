"""Record each local day's capacity use and queue waits.

The capacity publisher hands every reading over as it is made. A thread of its
own saves the intervals between them, and every five minutes it works the
recent days out again and replaces ``machine_capacity_days.json``. A step that
fails is logged once and tried again on the next round. Until it works, the
file keeps the days it had: a day is never guessed, and never written as zero
because a lookup failed.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from sase.axe.capacity_calendar import LocalDay, local_date, local_day, zone_name
from sase.axe.capacity_days_file import (
    MACHINE_CAPACITY_DAYS_LIMIT,
    MachineCapacityDay,
    machine_capacity_days_file_path,
    read_machine_capacity_days,
    write_machine_capacity_days,
)
from sase.axe.capacity_intervals import (
    LIMIT_METRIC,
    MEASURED_METRIC,
    USED_METRIC,
    CapacityIntervals,
)
from sase.axe.capacity_queue_waits import QueueWaits, RecoveryStoppedError
from sase.telemetry._config import get_telemetry_config
from sase.telemetry.intervals import counter_total

_SAVE_INTERVAL_SECONDS = 15.0
_PUBLISH_INTERVAL_SECONDS = 300.0
_FIRST_PUBLISH_DELAY_SECONDS = 30.0
#: How long a stopping scheduler waits for the last intervals to be saved.
_STOP_TIMEOUT_SECONDS = 2.0
#: A start is stamped just before it is saved, so a day stays open this long.
_FINISH_GRACE_SECONDS = 60.0


@dataclass(frozen=True, slots=True)
class _Measured:
    seconds: float
    used: float
    limit: float


class CapacityDayRecorder:
    """Saves capacity intervals and publishes the days they add up to."""

    def __init__(
        self,
        *,
        log_fn: Callable[[str], None],
        path: Path | None = None,
        queue_waits: QueueWaits | None = None,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self._log_fn = log_fn
        self._path = machine_capacity_days_file_path() if path is None else path
        self._queue_waits = QueueWaits() if queue_waits is None else queue_waits
        self._now_fn = now_fn
        self._intervals = CapacityIntervals()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._failing: set[str] = set()
        # Both are true once per process, since a crash can leave work behind.
        self._must_scan = True
        self._must_recover = True

    def observe(
        self, used: float, limit: float, *, unix: float, monotonic: float
    ) -> None:
        """Take one valid capacity reading. Only touches memory."""
        self._intervals.observe(used, limit, unix=unix, monotonic=monotonic)

    def observe_gap(self, *, unix: float) -> None:
        """Take a tick that has no usable reading. Only touches memory."""
        self._intervals.observe_gap(unix=unix)

    def start(self) -> None:
        """Start the recorder's daemon thread once."""
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run, name="sase-capacity-day-recorder", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Save what is queued and stop, within a short bounded time."""
        self._stop_event.set()
        if self._thread is not None:
            self._thread.join(timeout=_STOP_TIMEOUT_SECONDS)

    def save(self) -> bool:
        """Save the queued intervals; return whether all of them are saved."""
        return self._attempt("saving capacity intervals", self._intervals.save_pending)

    def publish(self) -> bool:
        """Work the recent days out and write them; return whether that worked."""
        self.save()
        return self._attempt("publishing capacity days", self._publish)

    def _run(self) -> None:
        publish_at = time.monotonic() + _FIRST_PUBLISH_DELAY_SECONDS
        while not self._stop_event.wait(_SAVE_INTERVAL_SECONDS):
            if time.monotonic() >= publish_at:
                self.publish()
                publish_at = time.monotonic() + _PUBLISH_INTERVAL_SECONDS
            else:
                self.save()
        self.save()

    def _publish(self) -> None:
        now = self._now_fn()
        zone = zone_name()
        today = local_date(now)
        window = [
            today - timedelta(days=age) for age in range(MACHINE_CAPACITY_DAYS_LIMIT)
        ]
        stored = read_machine_capacity_days(self._path)
        # Days of another zone are worked out again, never relabeled.
        same_zone = stored is not None and stored.timezone == zone
        saved = {day.day: day for day in stored.days} if stored and same_zone else {}
        kept = {
            day.isoformat(): saved[day.isoformat()]
            for day in window
            if day.isoformat() in saved
        }
        scan = self._must_scan or not same_zone
        measured = {
            day: amounts
            for day in window
            if scan or _revisit(day, today, kept.get(day.isoformat()))
            if (amounts := _measured(local_day(day), now)) is not None
        }
        self._recover_starts([local_day(day) for day in measured], kept, now)

        uncounted = False
        for day, amounts in measured.items():
            entry = self._entry(local_day(day), amounts, now)
            if entry is None:
                uncounted = True
                continue
            earlier = kept.get(entry.day)
            # Fewer measured seconds than before means that the store lost some.
            if (
                earlier is not None
                and earlier.finished
                and (
                    not entry.finished
                    or entry.measured_seconds < earlier.measured_seconds - 1
                )
            ):
                continue
            kept[entry.day] = entry
        if not same_zone and self._must_recover and stored is not None:
            # Nothing could be counted yet, so keep the days of the old zone.
            return
        write_machine_capacity_days(
            kept.values(), timezone=zone, computed_at=now, path=self._path
        )
        self._queue_waits.forget_before(local_day(window[-1]).start)
        # Look at every day again when one could not be counted, and when a clock
        # that jumped may have pushed good days out of the window for a while.
        self._must_scan = self._must_recover or uncounted or len(kept) < len(saved)

    def _recover_starts(
        self, days: list[LocalDay], kept: dict[str, MachineCapacityDay], now: float
    ) -> None:
        """Recover missed queue waits after a start and before a day finishes."""
        if not days:
            return
        span = self._attempt_value("reading queue waits", self._queue_waits.recovered)
        since, through = span if span is not None else (now, 0.0)
        needed = [
            day.start
            for day in days
            if self._must_recover
            or day.start < since
            or (
                through < day.end + _FINISH_GRACE_SECONDS <= now
                and not _is_finished(kept.get(day.date.isoformat()))
            )
        ]
        if not needed:
            return

        def recover() -> None:
            self._queue_waits.recover(
                min(needed), now=now, should_stop=self._stop_event.is_set
            )

        if self._attempt("recovering queue waits", recover):
            self._must_recover = False

    def _entry(
        self, day: LocalDay, measured: _Measured, now: float
    ) -> MachineCapacityDay | None:
        """Return the day's totals, or ``None`` while its queue waits are unknown."""
        span = self._queue_waits.recovered()
        if self._must_recover or span is None or span[0] > day.start:
            return None
        settled_at = day.end + _FINISH_GRACE_SECONDS
        queued, waited = self._queue_waits.totals(day.start, day.end)
        return MachineCapacityDay(
            day=day.date.isoformat(),
            finished=(
                now >= settled_at
                and span[1] >= settled_at
                and self._intervals.settled_through(day.end)
            ),
            day_seconds=day.seconds,
            # Adding up thousands of floats can overshoot by a hair.
            measured_seconds=min(round(measured.seconds, 3), day.seconds),
            used_unit_seconds=round(measured.used, 3),
            limit_unit_seconds=round(measured.limit, 3),
            queued=queued,
            queue_wait_seconds=round(waited, 3),
        )

    def _attempt(self, what: str, step: Callable[[], None]) -> bool:
        """Run *step*; log the first of its failures in a row, and its recovery."""
        try:
            step()
        except RecoveryStoppedError:
            return False
        except Exception as exc:  # noqa: BLE001 - the recorder must outlive any failure.
            if what not in self._failing:
                self._failing.add(what)
                self._log(f"[sase] {what} failed: {type(exc).__name__}: {exc}")
            if _is_damaged(exc):
                self._discard_queue_waits()
            return False
        if what in self._failing:
            self._failing.discard(what)
            self._log(f"[sase] {what} works again")
        return True

    def _attempt_value(
        self, what: str, step: Callable[[], tuple[float, float] | None]
    ) -> tuple[float, float] | None:
        found: list[tuple[float, float] | None] = []
        self._attempt(what, lambda: found.append(step()))
        return found[0] if found else None

    def _discard_queue_waits(self) -> None:
        self._must_recover = True
        try:
            self._queue_waits.discard()
        except OSError as exc:
            self._log(f"[sase] could not replace the queue-wait index: {exc}")

    def _log(self, message: str) -> None:
        try:
            self._log_fn(message)
        except Exception:  # noqa: BLE001 - a broken log must not stop the recorder.
            pass


def new_capacity_day_recorder(
    log_fn: Callable[[str], None],
) -> CapacityDayRecorder | None:
    """Return a recorder, or ``None`` when telemetry is off or it cannot start."""
    try:
        if not get_telemetry_config().enabled:
            return None
        return CapacityDayRecorder(log_fn=log_fn)
    except Exception as exc:  # noqa: BLE001 - the scheduler runs without it.
        log_fn(f"[sase] capacity days are not recorded: {type(exc).__name__}: {exc}")
        return None


def _revisit(day: date, today: date, saved: MachineCapacityDay | None) -> bool:
    if today - day <= timedelta(days=1):
        return True
    return saved is not None and not saved.finished


def _is_finished(saved: MachineCapacityDay | None) -> bool:
    return saved is not None and saved.finished


def _measured(day: LocalDay, now: float) -> _Measured | None:
    """Return what the store holds for *day*, or ``None`` without a measurement."""
    if not (_is_exact(day.start, now) and _is_exact(day.end, now)):
        return None
    seconds = counter_total(MEASURED_METRIC, start=day.start, end=day.end)
    if round(seconds, 3) <= 0:
        return None
    used = counter_total(USED_METRIC, start=day.start, end=day.end)
    limit = counter_total(LIMIT_METRIC, start=day.start, end=day.end)
    if round(limit, 3) <= 0:
        return None
    return _Measured(seconds, used, limit)


def _is_exact(midnight: int, now: float) -> bool:
    """Return whether the store can still split its totals at *midnight*.

    Old samples are folded into 5-minute and then hourly rows. In a zone that is
    not a whole number of hours from UTC, an hourly row can span midnight.
    """
    retention = get_telemetry_config().retention
    return not any(
        midnight % width and midnight - width < now - age
        for width, age in (
            (300, retention.raw_seconds),
            (3600, retention.rollup_5m_seconds),
        )
    )


def _is_damaged(exc: Exception) -> bool:
    """Return whether *exc* says that the queue-wait index is not a database."""
    return isinstance(exc, sqlite3.DatabaseError) and not isinstance(
        exc, sqlite3.OperationalError
    )


__all__ = ["CapacityDayRecorder", "new_capacity_day_recorder"]
