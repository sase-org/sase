"""Tell the runner which turn an escaping exception belongs to.

One runner process can work through several turns, each with its own artifacts
directory. When the execution loop raises instead of returning, the runner only
knows the directory it was launched with, so the loop names the failing turn on
the exception itself.
"""

from __future__ import annotations

import json
import os

_TURN_DIR_ATTRIBUTE = "sase_failing_turn_dir"


def name_failing_turn(exc: BaseException, turn_dir: str) -> None:
    """Record on *exc* that it ended the turn in *turn_dir*."""
    try:
        setattr(exc, _TURN_DIR_ATTRIBUTE, turn_dir)
    except Exception:  # noqa: BLE001 - an exception may refuse attributes.
        return


def failing_turn_dir(exc: BaseException) -> str | None:
    """Return the turn directory recorded on *exc*, if any."""
    turn_dir = getattr(exc, _TURN_DIR_ATTRIBUTE, None)
    return turn_dir if isinstance(turn_dir, str) and turn_dir else None


def recorded_turn_name(turn_dir: str) -> str | None:
    """Return the agent name in *turn_dir*'s own metadata, if readable."""
    try:
        with open(os.path.join(turn_dir, "agent_meta.json"), encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, ValueError):
        return None
    name = meta.get("name") if isinstance(meta, dict) else None
    return name if isinstance(name, str) and name else None


__all__ = ["failing_turn_dir", "name_failing_turn", "recorded_turn_name"]
