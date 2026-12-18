"""Resolve the bead assigned to the current SASE turn."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path


def resolve_assigned_bead_id(
    *,
    env: Mapping[str, str] | None = None,
    artifacts_dir: Path | str | None = None,
) -> str | None:
    """Return the current turn's assigned bead from launch env or live metadata.

    Launch environment values take precedence over durable metadata. The
    phase association is more specific than a generic bead association.
    """
    from sase.bead.work_types import SASE_BEAD_ID_ENV, SASE_PHASE_BEAD_ID_ENV

    environment = os.environ if env is None else env
    for key in (SASE_PHASE_BEAD_ID_ENV, SASE_BEAD_ID_ENV):
        value = _clean_id(environment.get(key))
        if value:
            return value

    directory = artifacts_dir
    if directory is None:
        directory = environment.get("SASE_ARTIFACTS_DIR")
    if not directory:
        return None

    try:
        raw_meta = json.loads(
            (Path(directory) / "agent_meta.json").read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(raw_meta, dict):
        return None
    return _clean_id(raw_meta.get("phase_bead_id")) or _clean_id(
        raw_meta.get("bead_id")
    )


def _clean_id(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


__all__ = ["resolve_assigned_bead_id"]
