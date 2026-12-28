"""Warn about a paused workspace, then prove it safe to release on a later sweep.

The delivery receipt follows the hold across revisions. Keep it beside the
ledger so warning the user cannot invalidate a pending resume.
"""

from __future__ import annotations

import logging
import shlex
import time
from dataclasses import replace
from pathlib import Path
from typing import Any
from uuid import uuid4

from sase.agent.hijack import ledger
from sase.agent.hijack.core import agent_hijack_reboot_expiry
from sase.agent.hijack.locks import acquire_hijack_lock
from sase.core.time import format_local, parse_local
from sase.notification_gates.durability import atomic_write_json, file_lock
from sase.reboot.records import UnreadableRecord, read_record
from sase.running_field import WorkspaceClaim

_log = logging.getLogger(__name__)
_SENDER = "reboot_recovery"

type _Json = dict[str, Any]


def _receipt_path(record: _Json) -> Path:
    path = ledger.hijack_record_path(record["hijack_id"])
    return path.parent / "expiry" / path.name


def expiry_status(record: _Json, ttl_days: int) -> _Json:
    """Read the core's deadline and action, plus any warning delivery problem."""
    try:
        receipt = read_record(_receipt_path(record))
    except UnreadableRecord as error:
        receipt = {"warning_error": str(error)}
    start = parse_local(record.get("hijacked_at"))
    decision = agent_hijack_reboot_expiry(
        {
            "record": record,
            "hijacked_at": start.timestamp() if start else None,
            "ttl_days": ttl_days,
            "now": time.time(),
            "warned_key": receipt.get("warned_key"),
            "warned_at": receipt.get("warned_at"),
        }
    )
    return {
        **decision,
        "warned_at": receipt.get("warned_at"),
        "warning_error": receipt.get("warning_error"),
    }


def _post_warning(record: _Json, decision: _Json) -> None:
    from sase.core.agent_identity_facade import present_agent_name
    from sase.notifications.models import Notification, normalize_notification_tags
    from sase.notifications.store import append_notification, load_notifications

    key = decision["warning_key"]
    # A crash may have left a delivered (even dismissed) row but no receipt.
    for row in load_notifications(include_dismissed=True):
        if row.sender == _SENDER and row.dedup_key == key:
            posted = parse_local(row.timestamp)
            if posted and decision["warn_at"] <= posted.timestamp() <= time.time():
                return

    name = present_agent_name(record["agent_name"])
    deadline = format_local(decision["expires_at"], "%Y-%m-%d %H:%M:%S %Z")
    workspace = f"workspace #{record['workspace_num']}"
    notes = [f"SASE paused {name} for a reboot."]
    if time.time() >= decision["expires_at"]:
        notes.append(
            f"The deadline was {deadline}. The next cleanup may release {workspace}."
        )
    else:
        notes.append(f"SASE may release {workspace} on {deadline}.")
    save = record.get("save_result") or {}
    if save.get("state") != "verified":
        notes.append(
            f"Work not saved ({save.get('reason') or 'no verified snapshot'})."
        )
    notes.append(
        f"To continue in this workspace, run sase reboot resume {shlex.quote(name)}"
    )
    append_notification(
        Notification(
            id=str(uuid4()),
            timestamp=ledger.timestamp_for(),
            sender=_SENDER,
            icon="⏻",
            color="#D14343",
            notes=notes,
            tags=normalize_notification_tags(["reboot", "needs-you"]),
            dedup_key=key,
        )
    )


def _warn(record: _Json, decision: _Json) -> None:
    path = _receipt_path(record)
    try:
        _post_warning(record, decision)
        atomic_write_json(
            path, {"warned_key": decision["warning_key"], "warned_at": time.time()}
        )
    except Exception as error:
        reason = str(error) or "could not post the expiry warning"
        _log.warning("Cannot warn about %s: %s", record["hijack_id"], reason)
        atomic_write_json(path, {"warning_error": reason})


def sweep_reboot_hold(
    project_file: str, claim: WorkspaceClaim, record: _Json, ttl_days: int
) -> _Json | None:
    """Return the expired ledger record only to the sweep that won the CAS."""
    hijack_id = record["hijack_id"]
    try:
        # Serialize only competing sweeps. Resume never waits for notification
        # I/O or for a potentially slow Git capture.
        with file_lock(_receipt_path(record).with_suffix(".lock"), timeout=0):
            decision = expiry_status(record, ttl_days)
            if decision["action"] not in {"warn", "verify"}:
                return None
            if (
                ledger.read_hijack_record_payload(ledger.hijack_record_path(hijack_id))
                != record
            ):
                return None
            if decision["action"] == "warn":
                _warn(record, decision)
                return None
            return _verify_and_expire(project_file, claim, record)
    except Exception as error:
        _log.warning("Keeping paused workspace for %s: %s", hijack_id, error)
        return None


def _verify_and_expire(
    project_file: str, claim: WorkspaceClaim, record: _Json
) -> _Json | None:
    from sase.ace.patch import patch_lock
    from sase.reboot._pause_stop import check_paused_member
    from sase.reboot.facts import turn_of_process
    from sase.reboot.pause import recheck_pause_save
    from sase.reboot.records import read_turn_records

    hijack_id = record["hijack_id"]
    saved = record["interrupted_turn"]
    turn = turn_of_process(
        [
            read_turn_records(saved["artifacts_dir"]),
            read_turn_records(saved["turn_dir"]),
        ]
    )
    if (
        turn.project_file != project_file
        or record["project_file"] != project_file
        or turn.turn_dir != record["artifacts_dir"]
        or turn.pid != saved["pid"]
        or turn.process_identity != saved["process_identity"]
        or turn.process_identity != record["process_identity_token"]
        or turn.pid != claim.pid
        or claim.workspace_num != record["workspace_num"]
    ):
        return None
    turn = replace(turn, claim=saved["claim"])
    result = recheck_pause_save(record)
    with acquire_hijack_lock("record", ledger.hijack_record_lock_path(hijack_id)):
        current = ledger.read_hijack_record_payload(
            ledger.hijack_record_path(hijack_id)
        )
        if not current or current != record:
            return None
        with patch_lock(project_file):
            if check_paused_member(turn, current) != claim.to_line().strip():
                return None
            if result is not None:
                current = ledger.cas_advance_record_locked(
                    current, {"event": "record_save", "save_result": result}
                )
        save = current["save_result"]
        if save["state"] != "verified":
            _log.warning("Cannot save %s for expiry: %s", hijack_id, save["reason"])
            return None
        # Terminal CAS also frees the target slot. Keep it outside patch_lock.
        # release_workspace checks the launch timestamp and PID under its own lock.
        return ledger.cas_advance_record_locked(current, {"event": "expire"})
