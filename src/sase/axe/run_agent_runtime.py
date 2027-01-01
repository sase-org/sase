"""Agent runtime formatting helpers for run-agent completion notifications."""

from __future__ import annotations

from datetime import datetime
import json
import logging
from pathlib import Path

from sase.ace.tui.models.agent_time import format_compact_duration
from sase.core.time import get_timezone
from sase.plan_chain import agent_session_value

log = logging.getLogger(__name__)


def _format_agent_run_runtime(
    *,
    launch_timestamp_suffix: str | None,
    run_started_at: str | None,
    completion_time: datetime,
) -> str | None:
    """Return the compact runtime for a terminal agent run.

    This mirrors the Agents-tab terminal leaf calculation: prefer the
    persisted execution-loop start time, and only fall back to the launch
    timestamp for historical rows that have no ``run_started_at``.
    """
    if run_started_at:
        start = _parse_iso_datetime(run_started_at)
        if start is None:
            return None
    else:
        start = _parse_launch_timestamp(launch_timestamp_suffix)
        if start is None:
            return None

    end = _normalize_for_delta(completion_time, start)
    return format_compact_duration((end - start).total_seconds())


def format_agent_session_runtime(
    *,
    artifacts_dir: str | Path | None,
    launch_timestamp_suffix: str | None,
    run_started_at: str | None,
    completion_time: datetime,
) -> str | None:
    """Return the compact runtime to show for a finishing turn's session.

    A turn outside any session shows its own runtime. ``None`` means the
    session total cannot be worked out; the turn's own time would be wrong.
    Never raises: a display string must not fail a run that finished.
    """
    if not artifacts_dir or not _names_agent_session(artifacts_dir):
        return _format_agent_run_runtime(
            launch_timestamp_suffix=launch_timestamp_suffix,
            run_started_at=run_started_at,
            completion_time=completion_time,
        )
    try:
        from sase.agent.session_runtime import agent_session_runtime_seconds

        seconds = agent_session_runtime_seconds(
            artifacts_dir,
            run_started_at=run_started_at,
            completion_time=completion_time,
        )
    except Exception:
        log.warning("Omitting the session runtime for %s", artifacts_dir, exc_info=True)
        return None
    if seconds is None:
        log.warning(
            "Omitting the session runtime for %s: its session is unavailable",
            artifacts_dir,
        )
        return None
    return format_compact_duration(seconds)


def _names_agent_session(artifacts_dir: str | Path) -> bool:
    try:
        meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text("utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(meta, dict) and bool(agent_session_value(meta))


def _parse_iso_datetime(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=get_timezone())
    return parsed


def _parse_launch_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    raw = value.strip()
    formats = (("%Y%m%d%H%M%S", 14), ("%y%m%d_%H%M%S", 13))
    for fmt, width in formats:
        candidate = raw[:width]
        try:
            parsed = datetime.strptime(candidate, fmt)
        except ValueError:
            continue
        return parsed.replace(tzinfo=get_timezone())
    return None


def _normalize_for_delta(value: datetime, reference: datetime) -> datetime:
    if value.tzinfo is None and reference.tzinfo is not None:
        return value.replace(tzinfo=reference.tzinfo)
    if value.tzinfo is not None and reference.tzinfo is None:
        return value.replace(tzinfo=None)
    return value
