"""How long ``sase update`` waits for a running launch, and how it says so."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Protocol

from rich.console import Console
from rich.text import Text

from sase.dev_update.code_swap_lock import CodeSwapWait
from sase.dev_update.execute import format_wait_duration

CLI_CODE_SWAP_WAIT_TIMEOUT_SECONDS = 10 * 60


class CodeSwapWaitFactory(Protocol):
    """Build the wait policy for one update run."""

    def __call__(self, notice_console: Console | None) -> CodeSwapWait: ...


def cli_code_swap_wait(
    notice_console: Console | None,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> CodeSwapWait:
    """Return the bounded wait policy ``sase update`` uses.

    ``notice_console`` gets one line per distinct blocker. Pass ``None`` when a
    live timeline already shows the wait on its running step.
    """
    timeout = float(CLI_CODE_SWAP_WAIT_TIMEOUT_SECONDS)
    announced: set[str] = set()

    def announce(blocked_by: str) -> None:
        if notice_console is None or blocked_by in announced:
            return
        announced.add(blocked_by)
        notice_console.print(
            Text(
                f"sase: waiting up to {format_wait_duration(timeout)} for "
                f"{blocked_by} to finish before updating"
            ),
            soft_wrap=True,
        )

    return CodeSwapWait(
        timeout_seconds=timeout, on_wait=announce, clock=clock, sleep=sleep
    )
