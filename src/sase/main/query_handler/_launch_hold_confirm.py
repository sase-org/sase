"""Confirm a broad ``%hold`` before an interactive ``sase run`` launch."""

import os
import sys
from collections.abc import Callable


def confirm_hold_arm(
    query: str,
    *,
    is_tty_fn: Callable[[], bool] | None = None,
    confirm_fn: Callable[[str], bool] | None = None,
) -> bool:
    """Return whether the launch should proceed, prompting when needed.

    Declines only when *query* arms a broad ``%hold`` on an interactive TTY
    session that is neither a running agent nor a durable proc. Every other
    launch proceeds unconditionally: the arm notification and the
    LaunchApproval preview already list the capture.
    """
    from sase.ops.models import PROC_ID_ENV

    if os.environ.get("SASE_AGENT") or os.environ.get(PROC_ID_ENV):
        return True
    is_tty = is_tty_fn or _stdin_stdout_are_tty
    if not is_tty():
        return True
    from sase.agent.launch_hold_preview import hold_confirmation_body

    body = hold_confirmation_body(query)
    if body is None:
        return True
    confirm = confirm_fn or _confirm_hold_interactively
    return confirm(body)


def _stdin_stdout_are_tty() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def _confirm_hold_interactively(body: str) -> bool:
    print(body)
    try:
        answer = input("Arm this hold? [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in {"y", "yes"}
