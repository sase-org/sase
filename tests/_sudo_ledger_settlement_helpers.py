"""Shared public helpers for sudo ledger settlement test modules."""

from __future__ import annotations

from typing import Any

from sase.notifications.store import load_notifications
from sase.sudo.finalize_notifications import VIEW_ERROR_REPORT_ACTION

__all__ = ["sudo_failure_rows"]


def sudo_failure_rows() -> list[Any]:
    return [
        row
        for row in load_notifications(include_dismissed=True)
        if row.action == VIEW_ERROR_REPORT_ACTION
        and row.action_data.get("request_kind") == "sudo"
    ]
