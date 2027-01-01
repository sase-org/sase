"""Saved starts and a fake artifact index for the capacity-day tests."""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from contextlib import AbstractContextManager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch

IndexRow = tuple[str, float | None, str | None, str | None]


def save_start(
    root: Path, run: str, started_at: float, wait_seconds: float, **fields: Any
) -> str:
    """Save a run's start the way admission does; return its directory."""
    artifacts_dir = root / "runs" / run
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "run_started_at": datetime.fromtimestamp(started_at, UTC).isoformat(),
        "runner_slot_wait_s": wait_seconds,
        **fields,
    }
    meta_path = artifacts_dir / "agent_meta.json"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    os.utime(meta_path, (started_at, started_at))
    return str(artifacts_dir)


def index_runs(rows: Sequence[str | IndexRow]) -> AbstractContextManager[Any]:
    """Make the artifact index list *rows*: run directories, or full rows."""
    listed = [(row, None, None, None) if isinstance(row, str) else row for row in rows]
    return patch(
        "sase.core.agent_scan_facade.load_agent_artifact_index_projection",
        return_value={"rows": listed},
    )


__all__ = ["IndexRow", "index_runs", "save_start"]
