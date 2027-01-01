"""Add up machine capacity over time, counting each second at most once.

The capacity publisher reports one reading every 15 seconds. Two readings in a
row bound an interval, which counts the earlier reading's units for as long as
it lasted. A tick only queues its interval in memory. The recorder's own thread
saves it, so a slow or broken store never delays the live reading.
"""

from __future__ import annotations

import math
import threading
from collections import deque
from dataclasses import dataclass

from sase.axe.capacity_calendar import split_at_midnight
from sase.telemetry.intervals import (
    CounterDeltas,
    latest_counter_second,
    record_counter_deltas,
)

USED_METRIC = "sase_capacity_used_unit_seconds_total"
LIMIT_METRIC = "sase_capacity_limit_unit_seconds_total"
MEASURED_METRIC = "sase_capacity_measured_seconds_total"

#: Two readings further apart than this say nothing about the time between.
_MAX_GAP_SECONDS = 120.0
#: How far the two clocks may drift apart over one interval. A larger step means
#: that the machine slept or somebody set the clock.
_MAX_CLOCK_DISAGREEMENT_SECONDS = 1.0
#: Four hours of intervals. Older ones are given up as not measured.
_MAX_PENDING = 960
#: One stable source, so that rollups hold one row per bucket, not one per run
#: of the scheduler.
_SOURCE = "capacity-days"


@dataclass(frozen=True, slots=True)
class _Reading:
    unix: float
    monotonic: float
    used: float
    limit: float


@dataclass(frozen=True, slots=True)
class _Interval:
    start: float
    end: float
    used: float
    limit: float


class CapacityIntervals:
    """Turns readings into saved intervals. Only one process may own one."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last: _Reading | None = None
        self._pending: deque[_Interval] = deque(maxlen=_MAX_PENDING)
        self._observed_until = -math.inf
        # Where the saved time ends. Only the saving thread touches these.
        self._credited_end: float | None = None
        self._credited_end_known = False

    def observe(
        self, used: float, limit: float, *, unix: float, monotonic: float
    ) -> None:
        """Take one reading, and queue the interval that it closes."""
        if not (math.isfinite(used) and math.isfinite(limit)) or used < 0 or limit <= 0:
            self.observe_gap(unix=unix)
            return
        reading = _Reading(unix, monotonic, used, limit)
        with self._lock:
            earlier, self._last = self._last, reading
            self._observed_until = unix
            if earlier is not None and _is_continuous(earlier, reading):
                self._pending.append(
                    _Interval(earlier.unix, unix, earlier.used, earlier.limit)
                )

    def observe_gap(self, *, unix: float) -> None:
        """Take a tick without a usable reading. The next one starts afresh."""
        with self._lock:
            self._last = None
            self._observed_until = unix

    def settled_through(self, moment: float) -> bool:
        """Return whether nothing more can be saved for the time before *moment*."""
        with self._lock:
            return self._observed_until >= moment and all(
                interval.start >= moment for interval in self._pending
            )

    def save_pending(self) -> None:
        """Save every queued interval, oldest first.

        Raises when the store fails. The interval stays queued then. The next
        call first asks the store whether it was saved after all.
        """
        while True:
            with self._lock:
                if not self._pending:
                    return
                interval = self._pending[0]
            self._save(interval)
            with self._lock:
                # A full queue may have dropped it meanwhile.
                if self._pending and self._pending[0] is interval:
                    self._pending.popleft()

    def _save(self, interval: _Interval) -> None:
        if not self._credited_end_known:
            self._credited_end = self._recover_credited_end(interval)
            self._credited_end_known = True
        start = interval.start
        if self._credited_end is not None:
            start = max(start, self._credited_end)
        if start >= interval.end:
            return
        pieces = [
            (_last_second(piece_end), _deltas(interval, piece_end - piece_start))
            for piece_start, piece_end in split_at_midnight(start, interval.end)
        ]
        # Not known again until the call returns: a failure may hide a commit.
        self._credited_end_known = False
        record_counter_deltas(pieces, source=_SOURCE)
        self._credited_end = interval.end
        self._credited_end_known = True

    def _recover_credited_end(self, interval: _Interval) -> float | None:
        """Work out where saved time ends after a start or an uncertain save."""
        saved = latest_counter_second(MEASURED_METRIC)
        if saved is None:
            return self._credited_end
        if self._credited_end is None or saved > _last_second(interval.end):
            return max(float(saved + 1), self._credited_end or 0.0)
        if saved == _last_second(interval.end):
            return max(self._credited_end, interval.end)
        return self._credited_end


def _is_continuous(earlier: _Reading, later: _Reading) -> bool:
    unix = later.unix - earlier.unix
    monotonic = later.monotonic - earlier.monotonic
    return (
        0 < unix <= _MAX_GAP_SECONDS
        and 0 < monotonic <= _MAX_GAP_SECONDS
        and abs(unix - monotonic) <= _MAX_CLOCK_DISAGREEMENT_SECONDS
    )


def _last_second(end: float) -> int:
    """Return the last whole second that an interval ending at *end* touches."""
    return math.ceil(end) - 1


def _deltas(interval: _Interval, seconds: float) -> CounterDeltas:
    return {
        USED_METRIC: interval.used * seconds,
        LIMIT_METRIC: interval.limit * seconds,
        MEASURED_METRIC: seconds,
    }


__all__ = [
    "CapacityIntervals",
    "LIMIT_METRIC",
    "MEASURED_METRIC",
    "USED_METRIC",
]
