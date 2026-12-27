"""Mark one staged monitor member as held, with no launch code behind it.

A held handoff must stay visible even when the code that starts or unwinds
monitors cannot be imported, for example after a sase update moved the source
under a live runner. This module therefore imports only what a runner already
has loaded.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any

from sase.axe.run_agent_helpers_artifacts import update_meta_field

logger = logging.getLogger(__name__)

_STAGED_STATE = "staged"


def _mark_stage_held(artifacts_dir: str, *, monitor_id: str, staged_id: str) -> None:
    """Flag *artifacts_dir*'s member as held.

    Only an existing member that is still ``staged`` for exactly this monitor
    and stage is touched. A discarded member stays gone, and one that already
    started, or that belongs to another stage, keeps its state.
    """
    if not monitor_id or not staged_id:
        return
    if _is_unstarted_member(
        _read_meta(artifacts_dir), monitor_id=monitor_id, staged_id=staged_id
    ):
        update_meta_field(artifacts_dir, "monitor_stage_held", True)


def mark_stage_held_after_failed_cleanup(
    artifacts_dir: str, *, monitor_id: str, staged_id: str
) -> None:
    """Log the cleanup failure being handled and still mark the stage held.

    Call this from an ``except`` block. It never raises, so the adoption
    failure that led here stays the one that is reported.
    """
    try:
        logger.exception(
            "held cleanup failed for staged monitor %s (stage %s) in %s",
            monitor_id,
            staged_id,
            artifacts_dir,
        )
        _mark_stage_held(artifacts_dir, monitor_id=monitor_id, staged_id=staged_id)
    except Exception:  # noqa: BLE001 - must not mask the original failure.
        logger.warning(
            "could not mark staged monitor %s as held", monitor_id, exc_info=True
        )


def _is_unstarted_member(
    meta: dict[str, Any], *, monitor_id: str, staged_id: str
) -> bool:
    return (
        meta.get("monitor_state") == _STAGED_STATE
        and meta.get("monitor_id") == monitor_id
        and meta.get("monitor_staged_id") == staged_id
    )


def _read_meta(artifacts_dir: str) -> dict[str, Any]:
    try:
        with open(
            os.path.join(artifacts_dir, "agent_meta.json"), encoding="utf-8"
        ) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


__all__ = ["mark_stage_held_after_failed_cleanup"]
