#!/usr/bin/env python3
"""Admit approved launches as soon as they are granted.

A recorded grant rings a doorbell that wakes this job. TaskTriage runs the same
pass every five minutes, so grants are still admitted while this job is disabled.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

from sase.bead.approved_launch import ring_admission_doorbell
from sase.chops.builtin import BuiltinChopRuntime, builtin_chop, run_builtin_chop
from sase.chops.sdk import ChopLogger, ChopResultBuilder
from sase.scripts._bead_gate_projects import enabled_project_stores
from sase.scripts._bead_task_triage_admission import (
    ADMISSION_BUSY,
    run_approved_launch_admission,
)

CHOP_NAME = "approved_launch_admission"
_COUNTERS = ("admitted", "admission_held", "admission_deferred", "admission_retired")


@builtin_chop(CHOP_NAME)
def _run(runtime: BuiltinChopRuntime) -> ChopResultBuilder:
    if runtime.context.dry_run:
        return _finish(runtime, {}, reason="dry_run")
    counters = run_approved_launch_admission(
        runtime, inventory_stores=_stores(runtime.log)
    )
    if ADMISSION_BUSY in counters:
        # The other pass may have read the journal before the grant that woke
        # this job. Ring again, so the next tick looks once more.
        ring_admission_doorbell()
        return _finish(runtime, {}, reason=ADMISSION_BUSY)
    return _finish(runtime, counters, reason=None if counters else "nothing_to_admit")


def _stores(log: ChopLogger) -> Iterator[tuple[str, Path]]:
    """List the projects only once the pass asks for them."""
    yield from enabled_project_stores(log, chop=CHOP_NAME).stores


def _finish(
    runtime: BuiltinChopRuntime, counters: dict[str, int], *, reason: str | None
) -> ChopResultBuilder:
    return runtime.emit_summary(
        {name: counters.get(name, 0) for name in _COUNTERS}, reason=reason
    )


def main() -> None:
    run_builtin_chop(CHOP_NAME)


if __name__ == "__main__":
    main()
