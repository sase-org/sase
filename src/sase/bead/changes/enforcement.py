"""What happens to a run whose agent ignored a change to its bead."""

from __future__ import annotations

from typing import Literal

BeadChangeEnforcement = Literal["observe", "enforce"]

DEFAULT_BEAD_CHANGE_ENFORCEMENT: BeadChangeEnforcement = "observe"


def get_bead_change_enforcement() -> BeadChangeEnforcement:
    """Return ``bead.changes.enforcement`` from the merged config.

    A missing or malformed value means ``observe``, so a typo in the config
    cannot start failing runs.
    """
    from sase.config import load_merged_config

    try:
        merged: object = load_merged_config()
    except Exception:  # noqa: BLE001 - see the docstring.
        return DEFAULT_BEAD_CHANGE_ENFORCEMENT
    bead = merged.get("bead") if isinstance(merged, dict) else None
    changes = bead.get("changes") if isinstance(bead, dict) else None
    value = changes.get("enforcement") if isinstance(changes, dict) else None
    return "enforce" if value == "enforce" else DEFAULT_BEAD_CHANGE_ENFORCEMENT


__all__ = [
    "DEFAULT_BEAD_CHANGE_ENFORCEMENT",
    "BeadChangeEnforcement",
    "get_bead_change_enforcement",
]
