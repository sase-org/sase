"""Shared private helpers for recovery confirmation modules."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Any

from sase.agent.hijack.recover_common import clean_string


def same_path(left: Any, right: Any) -> bool:
    left_value = clean_string(left)
    right_value = clean_string(right)
    return bool(
        left_value
        and right_value
        and os.path.normcase(os.path.normpath(left_value))
        == os.path.normcase(os.path.normpath(right_value))
    )


def process_identity_token(pid: int) -> str | None:
    from sase.core.process_identity import process_identity_token as read_token

    try:
        return read_token(int(pid)) or None
    except Exception:
        return None


def reap_direct_child(pid: int, *, attempts: int = 5, interval: float = 0.05) -> bool:
    """Reap a finished direct child without blocking.

    Returns whether ``os.waitpid`` reported the child as finished. A pid
    that is not our child (``ChildProcessError``) reports False: the caller
    still decides liveness from the process table and identity token.
    """
    for _ in range(max(1, attempts)):
        try:
            finished, _status = os.waitpid(int(pid), os.WNOHANG)
        except (ChildProcessError, OSError):
            return False
        if finished:
            return True
        time.sleep(max(0.0, interval))
    return False


def successor_is_alive(
    pid: int | None,
    expected_token: str | None,
    *,
    token_reader: Callable[[int], str | None] | None = None,
) -> bool:
    """Return whether the spawned successor is provably still running.

    An unknown pid assumes alive: the caller waits for the ceiling rather
    than killing a successor it cannot see. A reaped child, a missing or
    zombie process-table row, or a recycled identity token proves the
    successor is gone.
    """
    if pid is None:
        return True
    try:
        finished, _status = os.waitpid(int(pid), os.WNOHANG)
    except (ChildProcessError, OSError):
        finished = 0
    if finished:
        return False
    from sase.agent.process_tree import read_process_row

    row = read_process_row(int(pid))
    if row is None or row.is_dead:
        return False
    if expected_token:
        reader = token_reader or process_identity_token
        try:
            current = reader(int(pid))
        except Exception:
            current = None
        if current is not None and current != expected_token:
            return False
    return True
