"""Counter samples dated by when they were measured, not by when they flush.

The ordinary flusher dates every delta at flush time, drains each counter on
its own and may drop a batch. A caller that must save several counters
together, at a known second and at most once, uses these functions instead.
"""

from __future__ import annotations

import time
from collections.abc import Mapping, Sequence
from typing import Any

from sase.core.state_write_guard import assert_test_state_write_isolated
from sase.telemetry._config import get_telemetry_config
from sase.telemetry.query import query_range

CounterDeltas = Mapping[str, float]


def record_counter_deltas(
    pieces: Sequence[tuple[int, CounterDeltas]], *, source: str
) -> None:
    """Save every ``(second, deltas by metric)`` piece in one transaction.

    Tries once and lets the error out. The caller cannot know whether a failed
    call was saved until it asks :func:`latest_counter_second`.
    """
    from sase_core_rs import telemetry_record_batch  # type: ignore[import-untyped]

    config = get_telemetry_config()
    store_path = config.resolved_store_path
    assert_test_state_write_isolated(store_path, category="telemetry")
    samples: list[dict[str, Any]] = [
        {
            "ts": second,
            "metric": metric,
            "kind": "counter",
            "labels": {},
            "source": source,
            "value": value,
        }
        for second, deltas in pieces
        for metric, value in deltas.items()
    ]
    telemetry_record_batch(
        str(store_path),
        {
            "samples": samples,
            "now_ts": int(time.time()),
            "retention": config.retention.as_wire(),
        },
        config.busy_timeout_ms,
    )


def latest_counter_second(metric: str) -> int | None:
    """Return the newest second saved for *metric*, or ``None`` without any."""
    from sase_core_rs import telemetry_query_instant  # type: ignore[import-untyped]

    config = get_telemetry_config()
    store_path = config.resolved_store_path
    if not store_path.exists():
        return None
    result = telemetry_query_instant(
        str(store_path),
        {"metric": metric, "kind": "counter", "group_by": []},
        config.busy_timeout_ms,
    )
    return max((int(value["ts"]) for value in result["values"]), default=None)


def counter_total(metric: str, *, start: int, end: int) -> float:
    """Return what *metric* counted from *start* up to, but not including, *end*."""
    result = query_range(
        metric,
        kind="counter",
        start_ts=start,
        end_ts=end - 1,
        step_seconds=end - start,
        group_by=[],
        aggregation="sum",
    )
    return float(
        sum(point["value"] for series in result["series"] for point in series["points"])
    )


__all__ = [
    "CounterDeltas",
    "counter_total",
    "latest_counter_second",
    "record_counter_deltas",
]
