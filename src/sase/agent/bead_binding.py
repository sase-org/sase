"""Atomic one-way binding of a live agent turn to a bead."""

from __future__ import annotations

import fcntl
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any


# symvision: https://github.com/bobs-org/sase-bob.git
class BeadBindingError(RuntimeError):
    """A bead could not be bound to the current turn."""


# symvision: https://github.com/bobs-org/sase-bob.git
class BeadBindingConflictError(BeadBindingError):
    """The turn already has an incompatible bead association."""


# symvision: https://github.com/bobs-org/sase-bob.git
@dataclass(frozen=True, slots=True)
class BindTurnBeadResult:
    """Result of binding a turn to a bead."""

    bead_id: str
    changed: bool


# symvision: https://github.com/bobs-org/sase-bob.git
def bind_turn_bead(
    artifacts_dir: Path | str,
    bead_id: str,
    *,
    env: Mapping[str, str] | None = None,
) -> BindTurnBeadResult:
    """Bind a bead to ``agent_meta.json`` once, under an exclusive file lock.

    The bead becomes the turn's launch bead too, although the turn was launched
    for something else: canceling the bead then stops this turn like any agent
    that was launched for it.

    Existing launch-time bead associations and native helper turns are
    refused. Repeating the exact successful binding is idempotent.
    """
    requested = bead_id.strip() if isinstance(bead_id, str) else ""
    if not requested:
        raise BeadBindingError("bead_id must be a non-empty string")

    from sase.agent.launch_bead import (
        LAUNCH_BEAD_CLOSE_EVENT_FIELD,
        LAUNCH_BEAD_ID_FIELD,
        SWARM_OWNER_FIELD,
    )
    from sase.bead.work_types import (
        SASE_BEAD_ID_ENV,
        SASE_EPIC_BEAD_ID_ENV,
        SASE_PHASE_BEAD_ID_ENV,
    )

    environment = os.environ if env is None else env
    native_marker = (environment.get("SASE_NATIVE_HELPER") or "").strip().lower()
    if native_marker in {"1", "true", "yes", "on"}:
        raise BeadBindingConflictError("native helper turns cannot bind a bead")

    for key in (SASE_BEAD_ID_ENV, SASE_PHASE_BEAD_ID_ENV, SASE_EPIC_BEAD_ID_ENV):
        if _clean_id(environment.get(key)):
            raise BeadBindingConflictError(
                f"turn already has launch-time {key} association"
            )

    directory = Path(artifacts_dir)
    meta_path = directory / "agent_meta.json"
    lock_path = directory / ".agent_meta.lock"
    try:
        with lock_path.open("a+b") as lock_file:
            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
            try:
                if not meta_path.is_file():
                    raise BeadBindingError(
                        f"agent metadata does not exist: {meta_path}"
                    )
                try:
                    meta: Any = json.loads(meta_path.read_text(encoding="utf-8"))
                except (OSError, UnicodeError, json.JSONDecodeError) as exc:
                    raise BeadBindingError(
                        f"could not read agent metadata: {exc}"
                    ) from exc
                if not isinstance(meta, dict):
                    raise BeadBindingError("agent metadata must contain a JSON object")

                for key in ("phase_bead_id", "epic_bead_id"):
                    if _clean_id(meta.get(key)):
                        raise BeadBindingConflictError(
                            f"turn already has on-disk {key} association"
                        )
                existing = _clean_id(meta.get("bead_id"))
                if existing and existing != requested:
                    raise BeadBindingConflictError(
                        f"turn is already bound to bead {existing}"
                    )
                launched_for = _clean_id(meta.get(LAUNCH_BEAD_ID_FIELD))
                if existing == requested and launched_for == requested:
                    return BindTurnBeadResult(bead_id=requested, changed=False)

                meta["bead_id"] = requested
                if launched_for != requested:
                    meta[LAUNCH_BEAD_ID_FIELD] = requested
                    # They named the bead that this one replaces.
                    meta.pop(LAUNCH_BEAD_CLOSE_EVENT_FIELD, None)
                    meta.pop(SWARM_OWNER_FIELD, None)
                try:
                    from sase.axe.agent_meta import write_agent_meta_atomic

                    write_agent_meta_atomic(directory, meta)
                except Exception as exc:
                    raise BeadBindingError(
                        f"could not write agent metadata: {exc}"
                    ) from exc
                from sase.bead.changes.session import record_takeover

                # A swarm member may have followed the bead until now.
                record_takeover(directory)
                return BindTurnBeadResult(bead_id=requested, changed=True)
            finally:
                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    except BeadBindingError:
        raise
    except OSError as exc:
        raise BeadBindingError(f"could not lock agent metadata: {exc}") from exc


def _clean_id(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


__all__ = [
    "BeadBindingConflictError",
    "BeadBindingError",
    "BindTurnBeadResult",
    "bind_turn_bead",
]
