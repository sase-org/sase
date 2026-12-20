"""Durable history of finished update runs for ETA estimates.

Every call in this module blocks on a file lock and on appends, so every call
belongs off the UI thread; run them only in worker threads. Failures are
best-effort and never raise.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from sase.ace._update_runs_model import (
    UpdateRunHistory,
    UpdateRunRecord,
    is_foreign_update_run_schema,
    update_run_history_from_records,
    update_run_record_from_json,
    update_run_record_to_json,
)
from sase.ace._update_attempts_model import UpdateAttempt
from sase.core.paths import sase_subdir
from sase.logs._bounded import append_jsonl_record, log_file_lock

log = logging.getLogger(__name__)

_UPDATE_RUNS_FILE: Path | None = None

_MAX_BYTES = 512 * 1024
_LOCK_TIMEOUT_SECONDS = 2.0


def update_runs_path() -> Path:
    """Return the canonical update-runs JSONL path."""
    if _UPDATE_RUNS_FILE is not None:
        return _UPDATE_RUNS_FILE
    return sase_subdir("logs") / "update_runs.jsonl"


def record_update_run(
    attempt: UpdateAttempt,
    *,
    success: bool,
    finished_at: float,
    profile: str = "",
) -> None:
    """Append one finished run to the history log, best-effort."""
    from sase.ace._update_runs_model import update_run_profile

    resolved_profile = profile or update_run_profile(
        attempt.proc_type, "", attempt.label
    )
    try:
        duration = float(finished_at) - float(attempt.started_at)
    except (TypeError, ValueError):
        return
    record = UpdateRunRecord(
        attempt_id=attempt.attempt_id,
        profile=resolved_profile,
        proc_type=attempt.proc_type,
        label=attempt.label,
        stage=attempt.stage,
        started_at=float(attempt.started_at),
        finished_at=float(finished_at),
        duration_seconds=duration,
        outcome="success" if success else "failed",
    )
    payload = update_run_record_to_json(record)
    if payload is None:
        return
    path = update_runs_path()
    try:
        with log_file_lock(path, timeout=_LOCK_TIMEOUT_SECONDS):
            append_jsonl_record(path, payload, max_bytes=_MAX_BYTES, sort_keys=True)
    except Exception:
        log.debug("Failed to append update run history", exc_info=True)


def load_update_run_history() -> UpdateRunHistory:
    """Snapshot the newest successful apply durations per profile."""
    path = update_runs_path()
    rotated = path.with_name(f"{path.name}.1")
    lines: list[str] = []
    try:
        with log_file_lock(path, timeout=_LOCK_TIMEOUT_SECONDS):
            for segment in (rotated, path):
                try:
                    text = segment.read_text(encoding="utf-8")
                except FileNotFoundError:
                    continue
                except OSError:
                    log.debug("Update run history unreadable", exc_info=True)
                    return UpdateRunHistory(durations_by_profile={})
                lines.extend(text.splitlines())
    except Exception:
        log.debug("Update run history lock unavailable", exc_info=True)
        return UpdateRunHistory(durations_by_profile={})
    records: list[UpdateRunRecord] = []
    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue
        try:
            payload = json.loads(stripped)
        except ValueError:
            continue
        if is_foreign_update_run_schema(payload):
            continue
        record = update_run_record_from_json(payload)
        if record is None:
            continue
        records.append(record)
    try:
        return update_run_history_from_records(records)
    except Exception:
        log.debug("Update run history decode failed", exc_info=True)
        return UpdateRunHistory(durations_by_profile={})


def schedule_update_run_history_load(host: Any) -> None:
    """Load history off the UI thread, coalescing overlap (UI thread only)."""
    if getattr(host, "_update_run_history_in_flight", False):
        host._update_run_history_pending = True
        return
    host._update_run_history_in_flight = True
    host._update_run_history_pending = False
    try:
        host.run_worker(
            host._load_update_run_history_in_worker,
            thread=True,
            exclusive=False,
            group="startup-loads",
        )
    except Exception:
        host._update_run_history_in_flight = False
        log.debug("Failed to schedule update run history load", exc_info=True)
        deliver_empty_update_run_history(host)


def load_update_run_history_in_worker(host: Any) -> None:
    """Read history off-thread, then hand it to the UI thread."""
    try:
        history = load_update_run_history()
    except Exception:
        log.debug("Update run history load failed", exc_info=True)
        history = None
    try:
        host.call_from_thread(host._finish_update_run_history_load, history)
    except Exception:
        host._update_run_history_in_flight = False
        log.debug("Failed to finish update run history load", exc_info=True)


def finish_update_run_history_load(host: Any, history: Any | None) -> None:
    """Apply worker-loaded history, discarding stale deliveries (UI thread)."""
    pending = bool(getattr(host, "_update_run_history_pending", False))
    host._update_run_history_pending = False
    host._update_run_history_in_flight = False
    if pending:
        try:
            active = bool(getattr(host, "_update_lane_active", False))
        except Exception:
            active = False
        if active:
            schedule_update_run_history_load(host)
            return
    if history is None:
        history = UpdateRunHistory(durations_by_profile={})
    try:
        active = bool(getattr(host, "_update_lane_active", False))
    except Exception:
        active = False
    if not active:
        return
    try:
        from sase.ace.tui.widgets.updates_indicator import UpdatesAvailableIndicator

        indicator = host.query_one("#updates-indicator", UpdatesAvailableIndicator)
    except Exception:
        return
    try:
        indicator.set_run_history(history)
    except Exception:
        log.debug("Failed to push update history to badge", exc_info=True)


def deliver_empty_update_run_history(host: Any) -> None:
    """Push empty history so an active badge leaves loading (UI thread)."""
    try:
        active = bool(getattr(host, "_update_lane_active", False))
    except Exception:
        active = False
    if not active:
        return
    try:
        from sase.ace.tui.widgets.updates_indicator import UpdatesAvailableIndicator

        indicator = host.query_one("#updates-indicator", UpdatesAvailableIndicator)
        indicator.set_run_history(UpdateRunHistory(durations_by_profile={}))
    except Exception:
        log.debug("Failed to push empty update history to badge", exc_info=True)


__all__ = [
    "deliver_empty_update_run_history",
    "finish_update_run_history_load",
    "load_update_run_history",
    "load_update_run_history_in_worker",
    "record_update_run",
    "schedule_update_run_history_load",
    "update_runs_path",
]
