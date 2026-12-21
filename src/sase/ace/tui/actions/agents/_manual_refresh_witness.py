"""Witness for Agents-tab rows a manual This-tab refresh has to fix.

Capture is in-memory only. Marker stats and JSONL writes run off the
Textual pump through :func:`spawn_pump_free_task`.
"""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ...models.finalizer_row_state import presented_status_label
from ...util.pump_tasks import spawn_pump_free_task
from ..event_refresh._constants import _AGENTS_RELEVANT_ARTIFACT_MARKERS
from ._loading_refresh_polling import poll_agent_status_is_inflight

log = logging.getLogger(__name__)

MANUAL_FIXED_EVENT = "refresh.manual_fixed"
MANUAL_FIXED_ATTRIBUTION_FIELDS = frozenset(
    {
        "identity",
        "change_kind",
        "old_status",
        "new_status",
        "staleness_ms",
        "dir_watched",
        "poll_eligible",
        "prompt_mounted_since_change",
        "watcher_thread_alive",
        "last_auto_tick",
    }
)
_WITNESS_TASK_NAME = "sase-manual-refresh-witness"
_WITNESS_REGISTRY_ATTR = "_manual_refresh_witness_tasks"


@dataclass(frozen=True, slots=True)
class _VisibleRowProjection:
    """In-memory snapshot of one visible Agents-tab row."""

    identity: tuple[object, str, str | None]
    status: str
    unread: bool
    artifacts_dir: str | None
    poll_eligible: bool


@dataclass(frozen=True, slots=True)
class _VisibleRowDiff:
    """One added, removed, or presented-field change between captures."""

    identity: tuple[object, str, str | None]
    change_kind: str
    before: _VisibleRowProjection | None
    after: _VisibleRowProjection | None


def capture_visible_row_projection(
    app: Any,
) -> dict[tuple[object, str, str | None], _VisibleRowProjection]:
    """Project visible roster rows without touching disk."""
    unread = set(getattr(app, "_unread_completed_agent_ids", ())) | set(
        getattr(app, "_manual_unread_agent_ids", ())
    )
    rows: dict[tuple[object, str, str | None], _VisibleRowProjection] = {}
    for agent in getattr(app, "_agents", None) or ():
        try:
            identity = agent.identity
        except Exception:
            continue
        try:
            status = presented_status_label(agent)
        except Exception:
            status = str(getattr(agent, "status", "") or "")
        rows[identity] = _VisibleRowProjection(
            identity=identity,
            status=status,
            unread=identity in unread,
            artifacts_dir=_in_memory_artifacts_dir(agent),
            poll_eligible=bool(poll_agent_status_is_inflight(agent)),
        )
    return rows


def _diff_visible_row_projections(
    before: Mapping[tuple[object, str, str | None], _VisibleRowProjection],
    after: Mapping[tuple[object, str, str | None], _VisibleRowProjection],
) -> tuple[_VisibleRowDiff, ...]:
    """Return added, removed, and presented-field changes."""
    diffs: list[_VisibleRowDiff] = []
    for identity in sorted(set(before) | set(after), key=_identity_sort_key):
        old = before.get(identity)
        new = after.get(identity)
        if old is None and new is not None:
            diffs.append(
                _VisibleRowDiff(
                    identity=identity,
                    change_kind="added",
                    before=None,
                    after=new,
                )
            )
            continue
        if old is not None and new is None:
            diffs.append(
                _VisibleRowDiff(
                    identity=identity,
                    change_kind="removed",
                    before=old,
                    after=None,
                )
            )
            continue
        if old is None or new is None:
            continue
        if old.status == new.status and old.unread == new.unread:
            continue
        diffs.append(
            _VisibleRowDiff(
                identity=identity,
                change_kind="changed",
                before=old,
                after=new,
            )
        )
    return tuple(diffs)


def _capture_witness_context(app: Any) -> dict[str, Any]:
    """Snapshot watcher, prompt, and last auto-tick state for attribution."""
    last = getattr(app, "_last_auto_tick_outcome", None)
    return {
        "watcher_thread_alive": _watcher_thread_alive(app),
        "prompt_mounted": getattr(app, "_active_prompt_bar", None) is not None,
        "prompt_last_mounted_at": getattr(app, "_prompt_last_mounted_at", None),
        "last_auto_tick": dict(last) if isinstance(last, dict) else None,
        "app_instance_id": getattr(app, "_app_instance_id", None),
        "watched_paths": tuple(_watched_paths(app)),
    }


def note_manual_this_tab_refresh(app: Any) -> None:
    """Capture the visible roster before a This-tab ``source="manual"`` load."""
    try:
        app._manual_refresh_witness_before = capture_visible_row_projection(app)
        app._manual_refresh_witness_context = _capture_witness_context(app)
    except Exception:
        log.debug("manual refresh witness capture failed", exc_info=True)


def maybe_emit_manual_refresh_witness(app: Any) -> None:
    """Diff the captured roster after a manual apply and schedule JSONL writes."""
    try:
        _emit_manual_refresh_witness(app)
    except Exception:
        log.debug("manual refresh witness emit failed", exc_info=True)


def _schedule_manual_fixed_write(
    app: Any,
    diffs: tuple[_VisibleRowDiff, ...],
    context: Mapping[str, Any],
) -> None:
    """Write ``refresh.manual_fixed`` records off the Textual pump."""
    payload = tuple(diffs)
    context_copy = dict(context)

    async def _write() -> None:
        await asyncio.to_thread(_write_manual_fixed_records, payload, context_copy)

    spawn_pump_free_task(
        app,
        _write(),
        name=_WITNESS_TASK_NAME,
        registry_attr=_WITNESS_REGISTRY_ATTR,
    )


def _build_manual_fixed_records(
    diffs: tuple[_VisibleRowDiff, ...],
    context: Mapping[str, Any],
    *,
    now_ns: int | None = None,
) -> list[dict[str, Any]]:
    """Build one JSONL record per changed visible row (may stat markers)."""
    watched = {str(path) for path in context.get("watched_paths") or ()}
    clock_ns = time.time_ns() if now_ns is None else now_ns
    timestamp = datetime.now(UTC).isoformat()
    records: list[dict[str, Any]] = []
    for diff in diffs:
        artifacts_dir = _artifacts_dir_of(diff)
        mtime_ns = _newest_marker_mtime_ns(artifacts_dir)
        staleness_ms = _staleness_ms(mtime_ns, clock_ns)
        change_mtime_s = None if mtime_ns is None else mtime_ns / 1_000_000_000
        row = diff.after or diff.before
        records.append(
            {
                "timestamp": timestamp,
                "event": MANUAL_FIXED_EVENT,
                "pid": os.getpid(),
                "app_instance_id": context.get("app_instance_id"),
                "identity": _identity_payload(diff.identity),
                "change_kind": diff.change_kind,
                "old_status": None if diff.before is None else diff.before.status,
                "new_status": None if diff.after is None else diff.after.status,
                "changed_fields": _changed_fields(diff),
                "staleness_ms": staleness_ms,
                "dir_watched": _dir_is_watched(artifacts_dir, watched),
                "poll_eligible": False if row is None else row.poll_eligible,
                "prompt_mounted_since_change": _prompt_mounted_since_change(
                    context, change_mtime_s
                ),
                "watcher_thread_alive": bool(context.get("watcher_thread_alive")),
                "last_auto_tick": context.get("last_auto_tick"),
            }
        )
    return records


async def _summarize_visible_row_drift(
    before: Mapping[tuple[object, str, str | None], _VisibleRowProjection],
    after: Mapping[tuple[object, str, str | None], _VisibleRowProjection],
) -> tuple[int, int]:
    """Return ``(rows_changed, max_staleness_ms)``; stats run in a worker."""
    diffs = _diff_visible_row_projections(before, after)
    rows_changed = len(diffs)
    if rows_changed == 0:
        return 0, 0
    max_staleness_ms = await asyncio.to_thread(_max_staleness_ms, diffs)
    return rows_changed, max_staleness_ms


async def attach_auto_tick_freshness(
    app: Any,
    extra: dict[str, Any],
    before: Mapping[tuple[object, str, str | None], _VisibleRowProjection],
) -> None:
    """Fill ``refresh.auto_tick`` freshness fields and remember the outcome."""
    try:
        after = capture_visible_row_projection(app)
        rows_changed, max_staleness_ms = await _summarize_visible_row_drift(
            before, after
        )
    except Exception:
        log.debug("auto-tick freshness summary failed", exc_info=True)
        rows_changed, max_staleness_ms = 0, 0
    extra["rows_changed"] = rows_changed
    extra["max_staleness_ms"] = max_staleness_ms
    app._last_auto_tick_outcome = {
        "surfaces_reloaded": int(extra.get("surfaces_reloaded") or 0),
        "surfaces": str(extra.get("surfaces") or ""),
        "rows_changed": rows_changed,
        "max_staleness_ms": max_staleness_ms,
    }


def _emit_manual_refresh_witness(app: Any) -> None:
    before = getattr(app, "_manual_refresh_witness_before", None)
    if not isinstance(before, dict):
        return
    after = capture_visible_row_projection(app)
    diffs = _diff_visible_row_projections(before, after)
    context = getattr(app, "_manual_refresh_witness_context", None)
    if not isinstance(context, dict):
        context = _capture_witness_context(app)
    app._manual_refresh_witness_before = None
    app._manual_refresh_witness_context = None
    if not diffs:
        return
    _schedule_manual_fixed_write(app, diffs, context)


def _write_manual_fixed_records(
    diffs: tuple[_VisibleRowDiff, ...],
    context: Mapping[str, Any],
) -> None:
    from sase.logs.tui_telemetry import log_tui_agent_load

    for record in _build_manual_fixed_records(diffs, context):
        log_tui_agent_load(record)


def _in_memory_artifacts_dir(agent: Any) -> str | None:
    artifacts_dir = getattr(agent, "artifacts_dir", None)
    if isinstance(artifacts_dir, Path):
        artifacts_dir = str(artifacts_dir)
    if not isinstance(artifacts_dir, str) or not artifacts_dir:
        return None
    return os.path.normpath(artifacts_dir)


def _watched_paths(app: Any) -> set[str]:
    watcher = getattr(app, "_fs_watcher", None)
    table = getattr(watcher, "_wd_by_path", None)
    if not isinstance(table, dict):
        return set()
    return {os.path.normpath(str(path)) for path in table}


def _watcher_thread_alive(app: Any) -> bool:
    watcher = getattr(app, "_fs_watcher", None)
    if watcher is None:
        return False
    thread = getattr(watcher, "_thread", None)
    is_alive = getattr(thread, "is_alive", None)
    if not callable(is_alive) or not is_alive():
        return False
    stop = getattr(watcher, "_stop_event", None)
    is_set = getattr(stop, "is_set", None)
    return not (callable(is_set) and is_set())


def _dir_is_watched(artifacts_dir: str | None, watched: set[str]) -> bool:
    if not artifacts_dir:
        return False
    return os.path.normpath(artifacts_dir) in watched


def _artifacts_dir_of(diff: _VisibleRowDiff) -> str | None:
    for row in (diff.after, diff.before):
        if row is not None and row.artifacts_dir:
            return row.artifacts_dir
    return None


def _newest_marker_mtime_ns(artifacts_dir: str | None) -> int | None:
    if not artifacts_dir:
        return None
    newest: int | None = None
    for name in _AGENTS_RELEVANT_ARTIFACT_MARKERS:
        try:
            mtime_ns = os.stat(os.path.join(artifacts_dir, name)).st_mtime_ns
        except OSError:
            continue
        if newest is None or mtime_ns > newest:
            newest = mtime_ns
    return newest


def _staleness_ms(mtime_ns: int | None, now_ns: int) -> int | None:
    if mtime_ns is None:
        return None
    age_ms = (now_ns - mtime_ns) // 1_000_000
    return int(age_ms if age_ms > 0 else 0)


def _max_staleness_ms(diffs: tuple[_VisibleRowDiff, ...]) -> int:
    now_ns = time.time_ns()
    newest: int | None = None
    for diff in diffs:
        age_ms = _staleness_ms(_newest_marker_mtime_ns(_artifacts_dir_of(diff)), now_ns)
        if age_ms is None:
            continue
        if newest is None or age_ms > newest:
            newest = age_ms
    return int(newest or 0)


def _prompt_mounted_since_change(
    context: Mapping[str, Any],
    change_mtime_s: float | None,
) -> bool:
    if context.get("prompt_mounted"):
        return True
    last = context.get("prompt_last_mounted_at")
    if change_mtime_s is None or last is None:
        return False
    try:
        return float(last) >= float(change_mtime_s)
    except (TypeError, ValueError):
        return False


def _changed_fields(diff: _VisibleRowDiff) -> list[str]:
    if diff.change_kind != "changed" or diff.before is None or diff.after is None:
        return []
    fields: list[str] = []
    if diff.before.status != diff.after.status:
        fields.append("status")
    if diff.before.unread != diff.after.unread:
        fields.append("unread")
    return fields


def _identity_payload(identity: tuple[object, str, str | None]) -> dict[str, Any]:
    agent_type, cl_name, raw_suffix = identity
    type_value = getattr(agent_type, "value", agent_type)
    return {
        "type": str(type_value),
        "cl_name": cl_name,
        "raw_suffix": raw_suffix,
    }


def _identity_sort_key(
    identity: tuple[object, str, str | None],
) -> tuple[str, str, str]:
    agent_type, cl_name, raw_suffix = identity
    type_value = getattr(agent_type, "value", agent_type)
    return (str(type_value), cl_name, raw_suffix or "")
