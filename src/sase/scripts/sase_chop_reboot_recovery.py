#!/usr/bin/env python3
"""Bring back the agents that a restart of this machine cut off.

The service host already looked for them when it started. This job goes on from
there: it starts each waiting or queued agent again in its own place, as soon as
the network, the Git login, the provider and the beads allow it. A watched command
that was cut off is handed over to its follow-up agent in the same way. The job
finishes interrupted pauses and continues authorized work in the same workspace.
When everything is dealt with, the user gets one summary.

A planned restart can also fail to happen, because its command died or the machine
stayed up. The job then calls it off and continues what was paused for it.

``sase axe job run reboot_recovery -n`` only reports what is saved. It looks for
nobody, asks no network and writes nothing.
"""

from __future__ import annotations

from collections import Counter
from pathlib import Path

from sase.chops.builtin import BuiltinChopRuntime, builtin_chop, run_builtin_chop
from sase.chops.sdk import ChopResultBuilder
from sase.core import process_identity
from sase.notification_gates.durability import file_lock
from sase.notification_gates.models import GateError
from sase.reboot.errors import RebootStateMoved, RebootStoreBusy, RebootStoreError
from sase.reboot.recovery import RecoveryPass, due_agents, recover
from sase.reboot.store import RebootStore

CHOP_NAME = "reboot_recovery"
#: The timeout in ``default_config.yml`` leaves room for the last step after this.
WORK_SECONDS = 45.0
_LOCK_FILENAME = "reboot_recovery.lock"


@builtin_chop(CHOP_NAME)
def _run(runtime: BuiltinChopRuntime) -> ChopResultBuilder:
    done = RecoveryPass()
    if not process_identity.current_boot_id():
        # Without that, nobody can tell a restart from a crash.
        return _finish(runtime, done, reason="no_boot_id")
    if runtime.context.dry_run:
        return _finish(runtime, done, reason="dry_run")
    try:
        with file_lock(Path(runtime.context.state_dir) / _LOCK_FILENAME, timeout=0.0):
            done = recover(RebootStore(), seconds=WORK_SECONDS)
    except GateError as error:
        if error.code != "lock_timeout":
            raise
        return _finish(runtime, done, reason="already_running")
    except (RebootStoreBusy, RebootStateMoved) as error:
        runtime.log.info(f"[{CHOP_NAME}] Goes on at the next tick: {error}")
        return _finish(runtime, done, reason="busy")
    return _finish(runtime, done)


def _finish(
    runtime: BuiltinChopRuntime, done: RecoveryPass, *, reason: str | None = None
) -> ChopResultBuilder:
    for warning in done.warnings:
        runtime.log.warning(f"[{CHOP_NAME}] {warning}")
    for blocker, count in Counter(done.waiting.values()).items():
        runtime.log.info(f"[{CHOP_NAME}] {count} agent(s) wait: {blocker}")
    fields = {
        "decided": done.decided,
        "back": done.back,
        "not_started": done.not_started,
        "left": done.left,
        "waiting": len(done.waiting),
        "settled": int(done.settled),
        "canceled": int(done.canceled),
        "notices": done.notices,
        **_what_is_left(runtime),
    }
    if reason is None and not any(fields.values()):
        reason = "reboot_under_way" if done.planned else "nothing_to_recover"
    return runtime.emit_summary(fields, reason=reason)


def _what_is_left(runtime: BuiltinChopRuntime) -> dict[str, int]:
    """Count what the saved state still owes. This changes nothing."""
    try:
        state = RebootStore().read()
    except RebootStoreError as error:
        runtime.log.warning(f"[{CHOP_NAME}] {error}")
        state = None
    agents = {} if state is None or state.record is None else state.record["agents"]
    return {
        "boots_left": 0 if state is None else len(state.unhandled_boot_ids),
        "pending": 0 if state is None else len(due_agents(state)),
        "starting": sum(row["state"] == "starting" for row in agents.values()),
        "notices_left": 0 if state is None else len(state.pending_notices),
    }


def main() -> None:
    run_builtin_chop(CHOP_NAME)


if __name__ == "__main__":
    main()
