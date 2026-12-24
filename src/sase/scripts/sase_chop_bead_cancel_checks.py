#!/usr/bin/env python3
"""Stop the agents of canceled beads that nobody else has stopped yet.

``sase bead close`` and the TUI stop agents themselves, but only wait a moment.
This job finishes what they left. It also sees the cancels that a gate, another
machine or an app such as Bob made, and those whose command died.
"""

from __future__ import annotations

import time
from pathlib import Path

from sase.agent.bead_cancel import cancel_stops_agents
from sase.chops.builtin import BuiltinChopRuntime, builtin_chop, run_builtin_chop
from sase.chops.sdk import ChopResultBuilder
from sase.notification_gates.durability import file_lock
from sase.notification_gates.models import GateError
from sase.scripts._bead_cancel_checks_pass import (
    WORK_SECONDS,
    PassCounts,
    run_pass,
)
from sase.scripts._bead_cancel_checks_state import (
    STATE_FILENAME,
    read_state,
    write_state,
)

CHOP_NAME = "bead_cancel_checks"
_LOCK_FILENAME = "bead_cancel_checks.lock"


@builtin_chop(CHOP_NAME)
def _run(runtime: BuiltinChopRuntime) -> ChopResultBuilder:
    if runtime.context.dry_run:
        return _finish(runtime, PassCounts(), reason="dry_run")
    state_dir = Path(runtime.context.state_dir)
    try:
        with file_lock(state_dir / _LOCK_FILENAME, timeout=0.0):
            return _run_locked(runtime, state_dir / STATE_FILENAME)
    except GateError as exc:
        if exc.code != "lock_timeout":
            raise
        return _finish(runtime, PassCounts(), reason="already_running")


def _run_locked(runtime: BuiltinChopRuntime, state_path: Path) -> ChopResultBuilder:
    if not cancel_stops_agents():
        # Turned on again, the setting must not reach back to older cancels.
        state_path.unlink(missing_ok=True)
        return _finish(runtime, PassCounts(), reason="setting_is_off")
    state = read_state(state_path)
    counts = run_pass(
        state,
        lambda: write_state(state_path, state),
        now=time.time(),
        deadline=time.monotonic() + WORK_SECONDS,
    )
    reason = None if counts.stopped or counts.pending else "nothing_to_stop"
    return _finish(runtime, counts, reason=reason)


def _finish(
    runtime: BuiltinChopRuntime, counts: PassCounts, *, reason: str | None
) -> ChopResultBuilder:
    for warning in counts.warnings:
        runtime.log.warning(f"[{CHOP_NAME}] {warning}")
    result = runtime.emit_summary(counts.fields(), reason=reason)
    if counts.failed:
        result.status = "check_error"
    return result


def main() -> None:
    run_builtin_chop(CHOP_NAME)


if __name__ == "__main__":
    main()
