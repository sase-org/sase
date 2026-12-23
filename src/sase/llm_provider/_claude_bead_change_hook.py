"""PostToolUse hook that tells the root Claude agent its bead has changed.

The reminder in ``sase.main.bead_change_reminder`` only reaches an agent when
it runs a ``sase`` command. This hook gives Claude the same notice after any
tool call, once per set of changes.

Claude runs it as ``<sys.executable> -I <path>`` after every tool call, so the
check is **stdlib-only** and mirrors the one in that module: it reads the
bead's signal and the session's record, as sase-core's ``bead/change_ledger``
module describes. Only when there is something new to show does it load
``sase``, which owns the wording and the locked update of the record.

It reads one PostToolUse JSON payload on stdin and always exits 0. It prints
nothing for a native helper (a payload with an ``agent_id``), outside an
agent's turn, or when anything at all goes wrong.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterable
from typing import Any

_QUIET_ENV_VARS = ("SASE_MONITOR_ID", "SASE_TOOL_RUN_ID", "SASE_NATIVE_HELPER")
_PLAIN_PATH_BYTES = frozenset(b"abcdefghijklmnopqrstuvwxyz0123456789._-")


def main() -> int:
    """Read the PostToolUse payload on stdin and add any new notice to it."""
    try:
        payload = json.load(sys.stdin.buffer)
        if isinstance(payload, dict) and not payload.get("agent_id"):
            _remind_root_agent()
    except Exception:  # noqa: BLE001 - a missing or damaged file means no notice.
        pass
    return 0


def _remind_root_agent() -> None:
    session_id = os.environ.get("SASE_AGENT_TURN_SESSION")
    if not session_id or any(os.environ.get(name) for name in _QUIET_ENV_VARS):
        return
    bead_id = _assigned_bead_id()
    if not bead_id or not _has_new_changes(session_id, bead_id):
        return
    from sase.bead.changes.reminder import pending_change_reminder

    reminder = pending_change_reminder(session_id, bead_id)
    if reminder is None or reminder.repeated:
        return
    output = {
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": reminder.notice,
        }
    }
    sys.stdout.write(json.dumps(output))
    sys.stdout.flush()
    reminder.mark_shown()


def _assigned_bead_id() -> str:
    """Mirror ``sase.assigned_bead.resolve_assigned_bead_id``."""
    launched_for = _first_id(
        os.environ.get(name) for name in ("SASE_PHASE_BEAD_ID", "SASE_BEAD_ID")
    )
    if launched_for:
        return launched_for
    meta = _load(os.path.join(os.environ["SASE_ARTIFACTS_DIR"], "agent_meta.json"))
    return _first_id(meta.get(key) for key in ("phase_bead_id", "bead_id"))


def _first_id(values: Iterable[object]) -> str:
    ids = (value.strip() for value in values if isinstance(value, str))
    return next(filter(None, ids), "")


def _has_new_changes(session_id: str, bead_id: str) -> bool:
    """Return whether a change is unread and in no earlier notice."""
    signal_path, record_path = _ledger_paths(session_id, bead_id)
    signal = _load(signal_path)
    record = _load(record_path)
    known = {
        *record["baseline"]["event_ids"],
        *record["read"],
        *record["written"],
        *record["shown"],
    }
    return any(event["event_id"] not in known for event in signal["events"])


def _ledger_paths(session_id: str, bead_id: str) -> tuple[str, str]:
    """Return where core keeps the bead's signal and the session's record."""
    home = os.path.expanduser(os.environ.get("SASE_HOME") or "~/.sase")
    root = os.path.join(home, "bead_changes")
    bead = _path_component(bead_id)
    session = _path_component(session_id)
    return (
        os.path.join(root, "signals", f"{bead}.json"),
        os.path.join(root, "sessions", bead, f"{session}.json"),
    )


def _path_component(value: str) -> str:
    return "".join(
        chr(byte) if byte in _PLAIN_PATH_BYTES else f"%{byte:02X}"
        for byte in value.encode()
    )


def _load(path: str) -> Any:
    with open(path, "rb") as handle:
        return json.load(handle)


if __name__ == "__main__":
    raise SystemExit(main())
