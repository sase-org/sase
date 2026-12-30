"""What the saved files of one staged handoff prove about starting it again.

The held-handoff notice, the auto-restart healer, and host recovery all ask the
same questions of a turn's artifacts directory. They share these answers so a
notice never recommends a retry that recovery would refuse.

Every function reads only durable evidence and treats anything unreadable as
"not proven".
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

#: Kinds whose adoption delivers a successor turn recorded beforehand.
_SUCCESSOR_KINDS = frozenset({"pipe", "plan", "questions"})
_READOPTABLE_KINDS = frozenset({"gate", "monitor"}) | _SUCCESSOR_KINDS

_HELD_OUTCOME = "handoff_not_adopted"
_ADOPTED_OUTCOME = "adopted"


@dataclass(frozen=True)
class _HeldHandoff:
    """The current stage of a turn, held by a matching not-adopted receipt."""

    staged_id: str
    kind: str
    reason: str


def saved_state_supports_readopt(
    artifacts_dir: str | Path, record: Mapping[str, Any]
) -> bool:
    """Return whether *record*'s saved files are complete enough to retry it."""
    kind = record.get("kind")
    staged_id = record.get("staged_id")
    if kind not in _READOPTABLE_KINDS or not isinstance(staged_id, str):
        return False
    try:
        from sase.agent.staged_handoff import (
            read_provider_failure_record,
            read_staged_successor,
            read_staged_handoff_response,
        )

        root = str(artifacts_dir)
        if (
            kind in _SUCCESSOR_KINDS
            and read_staged_successor(root, staged_id=staged_id) is None
        ):
            if kind == "pipe":
                return False
            from sase.agent.held_approval import inspect_approval
            from sase.axe._run_agent_exec_staged_recovery_shared import (
                read_run_metadata,
            )
            from sase.axe.run_agent_exec_staged_recovery_facts import (
                observe_settlement,
                was_killed_or_discarded,
            )
            from sase.agent.bead_cancel import canceled_start

            meta = read_run_metadata(root)
            if (
                was_killed_or_discarded(root, meta)
                or canceled_start(root) is not None
                or observe_settlement(record, artifacts_dir=root, run_metadata=meta)[0]
                != "settled"
            ):
                return False
            inspect_approval(root, record)
            return True
        response = read_staged_handoff_response(staged_id, artifacts_dir=root)
        if response is None and read_provider_failure_record(root) is None:
            return False
        return kind != "monitor" or _monitor_member_is_intact(staged_id, record)
    except Exception:  # noqa: BLE001 - uncertain evidence means salvage.
        return False


def _monitor_member_is_intact(staged_id: str, record: Mapping[str, Any]) -> bool:
    from sase.monitor.staged_owner import (
        launch_payload_path,
        staged_monitor_member_artifacts_dir,
    )

    payload = record.get("payload")
    if not isinstance(payload, Mapping):
        return False
    monitor_id = payload.get("monitor_id")
    if not isinstance(monitor_id, str) or not monitor_id:
        return False
    member_dir = staged_monitor_member_artifacts_dir(monitor_id, staged_id, payload)
    return bool(
        member_dir
        and Path(member_dir).is_dir()
        and launch_payload_path(member_dir).is_file()
    )


def repairable_handoff(
    artifacts_dir: str | Path, failure: Mapping[str, Any]
) -> _HeldHandoff | None:
    """Return the held handoff that *failure* left behind and that can start again.

    *failure* is the turn's ``done.json``. All of this must hold:

    - the current stage has a matching not-adopted receipt;
    - that receipt records this very failure, so nothing has retried it since;
    - the saved files prove either a deliverable successor, a recoverable
      manual approval boundary, or a complete monitor or gate.
    """
    from sase.agent.staged_handoff import (
        read_adoption_receipt,
        read_staged_handoff,
    )

    root = str(artifacts_dir)
    try:
        record = read_staged_handoff(root)
        receipt = read_adoption_receipt(root)
        if record is None or receipt is None:
            return None
        staged_id = str(record.get("staged_id") or "")
        kind = str(record.get("kind") or "")
        reason = str(receipt.get("reason") or "")
        if (
            receipt.get("outcome") != _HELD_OUTCOME
            or not staged_id
            or receipt.get("staged_id") != staged_id
            or not _records_failure(reason, failure)
            or not saved_state_supports_readopt(root, record)
        ):
            return None
    except Exception:  # noqa: BLE001 - unreadable evidence proves nothing.
        return None
    return _HeldHandoff(staged_id=staged_id, kind=kind, reason=reason)


def _records_failure(reason: str, failure: Mapping[str, Any]) -> bool:
    """Return whether a held receipt's *reason* names *failure*'s exception.

    The receipt and the done marker format the same exception separately, so
    compare its message and not the text around it.
    """
    error = failure.get("error")
    if not isinstance(error, str):
        return False
    _type, separator, message = error.partition(": ")
    wanted = " ".join((message if separator else error).split())
    return bool(wanted) and wanted in " ".join(reason.split())


def adopted_refs(artifacts_dir: str | Path, staged_id: str) -> dict[str, Any] | None:
    """Return the refs of *staged_id*'s success receipt, or ``None`` without one."""
    receipt = _adopted_receipt(artifacts_dir)
    if receipt is None or not staged_id or receipt.get("staged_id") != staged_id:
        return None
    refs = receipt.get("refs")
    return dict(refs) if isinstance(refs, Mapping) else {}


def adopted_since_failure(
    artifacts_dir: str | Path, failure: Mapping[str, Any]
) -> bool:
    """Return whether the current stage was adopted after *failure* was recorded.

    A receipt older than the failure belongs to a handoff that worked, so the
    failure is something else.
    """
    receipt = _adopted_receipt(artifacts_dir)
    finished_at = failure.get("finished_at")
    if receipt is None or isinstance(finished_at, bool):
        return False
    if not isinstance(finished_at, (int, float)):
        return False
    try:
        adopted_at = datetime.fromisoformat(str(receipt.get("adopted_at")))
        return adopted_at.timestamp() > float(finished_at)
    except (ValueError, OverflowError, OSError):
        return False


def _adopted_receipt(artifacts_dir: str | Path) -> dict[str, Any] | None:
    from sase.agent.staged_handoff import read_adoption_receipt, read_staged_handoff

    try:
        record = read_staged_handoff(str(artifacts_dir))
        receipt = read_adoption_receipt(str(artifacts_dir))
    except Exception:  # noqa: BLE001 - unreadable evidence proves nothing.
        return None
    if (
        record is None
        or receipt is None
        or receipt.get("outcome") != _ADOPTED_OUTCOME
        or receipt.get("staged_id") != record.get("staged_id")
    ):
        return None
    return receipt


def handoff_effect_started(artifacts_dir: str | Path, staged_id: str) -> bool:
    """Return whether the stage's own work provably began, receipt or not.

    A submitted monitor, a recorded launch, or a verified pending approval
    can be reused without repeating the effect.
    """
    from sase.agent.staged_handoff import read_staged_handoff, read_staged_successor

    root = str(artifacts_dir)
    try:
        record = read_staged_handoff(root)
        if record is None or record.get("staged_id") != staged_id:
            return False
        if record.get("kind") == "monitor":
            from sase.procs.store import get_proc

            monitor_id = record["payload"].get("monitor_id")
            return bool(monitor_id) and get_proc(monitor_id) is not None
        if record.get("kind") not in _SUCCESSOR_KINDS:
            return False
        successor = read_staged_successor(root, staged_id=staged_id)
        if successor is None:
            if record["kind"] in {"plan", "questions"}:
                from sase.agent.held_approval import inspect_approval

                return inspect_approval(root, record).member is not None
            return False
        state = successor["delivery_state"]
        launched = type(successor["successor"].get("launch_pid")) is int
        return state in {"started", "terminal"} or (state == "submitted" and launched)
    except Exception:  # noqa: BLE001 - unreadable evidence proves nothing.
        return False


__all__ = [
    "adopted_refs",
    "adopted_since_failure",
    "handoff_effect_started",
    "repairable_handoff",
    "saved_state_supports_readopt",
]
