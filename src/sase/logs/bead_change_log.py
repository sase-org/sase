"""Durable log of runs that finished without reading a change to their bead.

With ``bead.changes.enforcement: observe``, such a run still finishes. Each one
adds a ``would_fail`` record to ``~/.sase/logs/bead_changes.jsonl``, so a person
can see what ``enforce`` would have stopped before turning it on. A record whose
``role`` is ``follower`` is only logged, because a follower never fails over a
missed change.

Records hold event IDs, kinds, origins, actors and times, never note or field
text. Logging is best-effort and never affects the run.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from pathlib import Path

from sase.core.bead_changes_facade import BeadChange, BeadSessionRole
from sase.core.paths import sase_subdir
from sase.logs._bounded import append_jsonl_record

_logger = logging.getLogger(__name__)


def _log_path() -> Path:
    return sase_subdir("logs") / "bead_changes.jsonl"


def log_ignored_bead_changes(
    *,
    run_id: str,
    artifacts_dir: str,
    session_id: str,
    bead_id: str,
    changes: Sequence[BeadChange],
    role: BeadSessionRole = "owner",
) -> None:
    """Record a run that ignored *changes*. Never raises.

    ``enforce`` would have failed it, unless *role* is ``follower``.
    """
    from sase.agent.identity import current_instant

    try:
        append_jsonl_record(
            _log_path(),
            {
                "timestamp": current_instant(),
                "event": "would_fail",
                "run_id": run_id,
                "artifacts_dir": artifacts_dir,
                "session_id": session_id,
                "bead_id": bead_id,
                "role": role,
                "changes": [change.to_wire() for change in changes],
            },
        )
    except Exception:  # noqa: BLE001 - logging never breaks a finishing run.
        _logger.warning("Could not write the bead-change log", exc_info=True)


__all__ = ["log_ignored_bead_changes"]
