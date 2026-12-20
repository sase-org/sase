"""Pure model for history-based update ETAs.

The badge learns from its own apply runs. This module holds the profile key,
quantile/rounding helpers, record codec, history selection, and the estimator.
Everything here is pure: callers pass samples and elapsed time explicitly and
never touch the clock, filesystem, or locks. Blocking JSONL I/O lives in
:mod:`sase.ace.update_runs`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal

HISTORY_WINDOW = 20
MIN_SAMPLES = 3
SPREAD_LIMIT = 2.0
TARGET_QUANTILE = 0.75
MIN_USEFUL_REMAINING_SECONDS = 10.0
EPISODE_GRACE_SECONDS = 5.0
TICK_SECONDS = 0.5

SCHEMA_VERSION = 1
MAX_DURATION_SECONDS = 86400.0

EstimateReason = Literal["too_few", "too_varied", "soon", "ok"]
RunOutcome = Literal["success", "failed"]


def update_stage_for(proc_type: str) -> Literal["plan", "apply"]:
    """Return the journal stage for *proc_type*."""
    return "plan" if proc_type == "update-preview" else "apply"


def update_run_profile(proc_type: str, cl_name: str, label: str) -> str:
    """Return the history profile key for one update run."""
    return f"{proc_type}|{cl_name or label}"


@dataclass(frozen=True, slots=True)
class UpdateRunRecord:
    """One finished update-lane run, used for ETA history."""

    attempt_id: str
    profile: str
    proc_type: str
    label: str
    stage: str
    started_at: float
    finished_at: float
    duration_seconds: float
    outcome: RunOutcome


@dataclass(frozen=True, slots=True)
class RunEstimate:
    """Result of estimating one running apply-stage run."""

    reason: EstimateReason
    sample_count: int
    raw_p75: float | None


@dataclass(frozen=True, slots=True)
class UpdateRunHistory:
    """Successful apply-stage durations per profile, newest first."""

    durations_by_profile: dict[str, tuple[float, ...]]

    def samples(self, profile: str) -> tuple[float, ...]:
        """Return newest-first successful apply durations for *profile*."""
        return self.durations_by_profile.get(profile, ())


def nearest_rank(values: list[float] | tuple[float, ...], q: float) -> float:
    """Return the nearest-rank quantile of *values*."""
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        raise ValueError("nearest_rank requires at least one value")
    clamped = min(1.0, max(0.0, q))
    rank = math.ceil(clamped * n)
    index = max(0, min(n - 1, rank - 1))
    return ordered[index]


def round_up_target(seconds: float) -> int:
    """Round *seconds* up to the displayed episode total."""
    value = max(0.0, seconds)
    if not math.isfinite(value):
        return 0
    if value < 60.0:
        return int(math.ceil(value / 5.0) * 5)
    if value < 3600.0:
        return int(math.ceil(value / 60.0) * 60)
    return int(math.ceil(value / 300.0) * 300)


def format_target(seconds: float) -> str:
    """Format *seconds* as the pill's ``~`` total after rounding up."""
    rounded = round_up_target(seconds)
    if rounded < 60:
        return f"~{rounded}s"
    if rounded < 3600:
        return f"~{rounded // 60}m"
    hours = rounded // 3600
    minutes = (rounded % 3600) // 60
    return f"~{hours}h{minutes:02d}m"


def estimate_run(
    samples: list[float] | tuple[float, ...],
    elapsed: float,
) -> RunEstimate:
    """Estimate one running apply run from surviving history samples."""
    now_elapsed = max(0.0, elapsed) if math.isfinite(elapsed) else 0.0
    pool = [
        sample for sample in samples if math.isfinite(sample) and sample > now_elapsed
    ]
    if len(pool) < MIN_SAMPLES:
        return RunEstimate(reason="too_few", sample_count=len(pool), raw_p75=None)
    p25 = nearest_rank(pool, 0.25)
    p75 = nearest_rank(pool, TARGET_QUANTILE)
    if p75 > SPREAD_LIMIT * p25:
        return RunEstimate(reason="too_varied", sample_count=len(pool), raw_p75=None)
    if p75 - now_elapsed < MIN_USEFUL_REMAINING_SECONDS:
        return RunEstimate(reason="soon", sample_count=len(pool), raw_p75=p75)
    return RunEstimate(reason="ok", sample_count=len(pool), raw_p75=p75)


def update_run_record_to_json(record: UpdateRunRecord) -> dict[str, Any] | None:
    """Serialize *record*, returning ``None`` when its durations are invalid."""
    if not _valid_duration(record.duration_seconds):
        return None
    if not _valid_duration(record.finished_at - record.started_at):
        return None
    for value in (
        record.started_at,
        record.finished_at,
        record.duration_seconds,
    ):
        if not isinstance(value, (int, float)) or not math.isfinite(value):
            return None
    return {
        "schema": SCHEMA_VERSION,
        "attempt_id": record.attempt_id,
        "profile": record.profile,
        "proc_type": record.proc_type,
        "label": record.label,
        "stage": record.stage,
        "started_at": record.started_at,
        "finished_at": record.finished_at,
        "duration_seconds": record.duration_seconds,
        "outcome": record.outcome,
    }


def is_foreign_update_run_schema(payload: object) -> bool:
    """Return whether a decoded document carries a schema other than 1."""
    return (
        isinstance(payload, dict)
        and "schema" in payload
        and not (type(payload["schema"]) is int and payload["schema"] == SCHEMA_VERSION)
    )


def update_run_record_from_json(payload: object) -> UpdateRunRecord | None:
    """Decode one record, returning ``None`` for malformed documents."""
    if not isinstance(payload, dict):
        return None
    schema = payload.get("schema")
    if type(schema) is not int or schema != SCHEMA_VERSION:
        return None
    attempt_id = payload.get("attempt_id")
    profile = payload.get("profile")
    proc_type = payload.get("proc_type")
    label = payload.get("label")
    stage = payload.get("stage")
    outcome = payload.get("outcome")
    started_at = _float_value(payload.get("started_at"))
    finished_at = _float_value(payload.get("finished_at"))
    duration_seconds = _float_value(payload.get("duration_seconds"))
    if (
        not isinstance(attempt_id, str)
        or not isinstance(profile, str)
        or not isinstance(proc_type, str)
        or not isinstance(label, str)
        or not isinstance(stage, str)
        or outcome not in ("success", "failed")
        or started_at is None
        or finished_at is None
        or duration_seconds is None
    ):
        return None
    if not _valid_duration(duration_seconds):
        return None
    outcome_value: RunOutcome = outcome  # type: ignore[assignment]
    return UpdateRunRecord(
        attempt_id=attempt_id,
        profile=profile,
        proc_type=proc_type,
        label=label,
        stage=stage,
        started_at=started_at,
        finished_at=finished_at,
        duration_seconds=duration_seconds,
        outcome=outcome_value,
    )


def update_run_history_from_records(
    records: list[UpdateRunRecord] | tuple[UpdateRunRecord, ...],
) -> UpdateRunHistory:
    """Build history from finished records, newest 20 successful applies each."""
    grouped: dict[str, list[UpdateRunRecord]] = {}
    for record in records:
        if record.stage != "apply" or record.outcome != "success":
            continue
        if not _valid_duration(record.duration_seconds):
            continue
        if not math.isfinite(record.finished_at):
            continue
        grouped.setdefault(record.profile, []).append(record)
    durations: dict[str, tuple[float, ...]] = {}
    for profile, items in grouped.items():
        items.sort(key=lambda item: (item.finished_at, item.attempt_id), reverse=True)
        durations[profile] = tuple(
            item.duration_seconds for item in items[:HISTORY_WINDOW]
        )
    return UpdateRunHistory(durations_by_profile=durations)


def _valid_duration(value: float | None) -> bool:
    if value is None or isinstance(value, bool):
        return False
    if not isinstance(value, (int, float)):
        return False
    if not math.isfinite(value):
        return False
    return 0.0 < value <= MAX_DURATION_SECONDS


def _float_value(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        result = float(value)
        return result if math.isfinite(result) else None
    return None


__all__ = [
    "EPISODE_GRACE_SECONDS",
    "HISTORY_WINDOW",
    "MAX_DURATION_SECONDS",
    "MIN_SAMPLES",
    "MIN_USEFUL_REMAINING_SECONDS",
    "RunEstimate",
    "RunOutcome",
    "EstimateReason",
    "SCHEMA_VERSION",
    "SPREAD_LIMIT",
    "TARGET_QUANTILE",
    "TICK_SECONDS",
    "UpdateRunHistory",
    "UpdateRunRecord",
    "estimate_run",
    "format_target",
    "is_foreign_update_run_schema",
    "nearest_rank",
    "round_up_target",
    "update_run_history_from_records",
    "update_run_profile",
    "update_run_record_from_json",
    "update_run_record_to_json",
    "update_stage_for",
]
