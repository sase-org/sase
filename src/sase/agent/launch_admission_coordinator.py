"""Detached launch-admission coordinator process.

The coordinator is started after approval when waits remain. It is not a proc
shell: it lives beside the launch-request bundle and acknowledges startup with
a JSON marker before supervising remaining units.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
from pathlib import Path

from sase.agent.env_hygiene import (
    scrub_agent_identity_env,
    scrub_chop_context_env,
    scrub_executor_ownership_env,
)
from sase.agent.launch_admission import (
    COORDINATOR_ENV,
    COORDINATOR_LOG_FILENAME,
    START_ACK_TIMEOUT_SECONDS,
    STARTED_FILENAME,
    admission_dir,
    install_coordinator_signal_flag,
    run_coordinator_in_bundle,
)
from sase.agent.launch_admission_store import (
    append_coordinator_log,
    live_coordinator_pid,
)
from sase.agent.launch_request_types import LaunchRequestError
from sase.detach_scope import detach_scope

_ACK_POLL_SECONDS = 0.05
_PID_WAIT_SECONDS = 5.0

#: Bounds re-execs that still see ``newer_schema`` with no swap-generation
#: change. After this many consecutive skewed pauses the coordinator logs,
#: notifies once, and exits nonzero without cancelling; the bundle stays
#: resumable by typed recovery.
REEXEC_ENV = "SASE_LAUNCH_ADMISSION_REEXECS"
MAX_SKEW_REEXECS = 3
REEXEC_WAIT_SECONDS = 120.0

_execv = os.execv


def start_detached_coordinator(response_dir: Path) -> int:
    """Spawn the coordinator grandchild and wait for its startup acknowledgement."""

    root = admission_dir(response_dir)
    root.mkdir(parents=True, exist_ok=True)
    started = root / STARTED_FILENAME
    live_pid = live_coordinator_pid(response_dir)
    if live_pid is not None:
        return live_pid
    previous_ack = started.read_bytes() if started.is_file() else None
    env = os.environ.copy()
    scrub_agent_identity_env(env)
    scrub_chop_context_env(env)
    scrub_executor_ownership_env(env)
    env[COORDINATOR_ENV] = "1"
    log_path = root / COORDINATOR_LOG_FILENAME
    launch = detach_scope(
        [
            sys.executable,
            "-m",
            "sase.agent.launch_admission_coordinator",
            str(response_dir),
        ],
        description="SASE launch admission coordinator",
        unit_prefix="sase-launch-admission",
    )
    with log_path.open("ab") as log_file:
        child = subprocess.Popen(
            launch.argv,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            start_new_session=launch.start_new_session,
            close_fds=True,
            env=env,
        )
    error = _wait_for_start_ack(started, child, previous=previous_ack)
    if error is not None:
        _terminate(child)
        raise LaunchRequestError("dispatch_failed", str(response_dir), error)
    return int(child.pid)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="sase.agent.launch_admission_coordinator")
    parser.add_argument("response_dir")
    args = parser.parse_args(argv)
    response_dir = Path(args.response_dir).expanduser()

    from sase.core.code_swap_epoch import (
        current_swap_generation,
        long_lived_swap_guard,
        snapshot_boot_swap_generation,
        wait_for_code_swap_writer,
    )

    snapshot_boot_swap_generation()
    swap_guard = long_lived_swap_guard()
    boot_generation = current_swap_generation()
    try:
        prior_reexecs = int(os.environ.get(REEXEC_ENV, "0") or "0")
    except ValueError:
        prior_reexecs = 0

    from sase.agent.launch_code_skew import code_skew_flag

    cancelled = install_coordinator_signal_flag()
    progress = run_coordinator_in_bundle(
        response_dir,
        cancelled=cancelled,
        pause_requested=lambda: bool(swap_guard() or code_skew_flag()),
    )
    if not progress.paused:
        _clear_reexec_env()
        return 0

    # Safe-boundary pause: the admission lock is already released by
    # ``run_coordinator_in_bundle``'s ``finally``. ``live_coordinator_pid``
    # still recognizes this PID after exec through ``process_identity_matches``
    # (exec keeps the start-time token), and the paused exit never notified
    # completion nor marked the outer chop batch paused.
    root = admission_dir(response_dir)
    skewed = code_skew_flag()
    current_generation = current_swap_generation()
    if skewed and current_generation == boot_generation:
        reexecs = prior_reexecs + 1
    else:
        reexecs = 0
    if reexecs >= MAX_SKEW_REEXECS:
        append_coordinator_log(
            root,
            "reexec_giveup",
            swap_generation=boot_generation,
            reason="newer_schema_without_swap",
            reexecs=reexecs,
        )
        _notify_skew_giveup(response_dir, boot_generation, reexecs)
        _clear_reexec_env()
        return 1
    os.environ[REEXEC_ENV] = str(reexecs)
    append_coordinator_log(
        root,
        "reexec",
        swap_generation=boot_generation,
        reason="newer_schema" if skewed else "code_swap",
        reexecs=reexecs,
    )
    wait_for_code_swap_writer(timeout_seconds=REEXEC_WAIT_SECONDS)
    _execv(
        sys.executable,
        [
            sys.executable,
            "-m",
            "sase.agent.launch_admission_coordinator",
            str(response_dir),
        ],
    )
    return 0


def _clear_reexec_env() -> None:
    os.environ.pop(REEXEC_ENV, None)


def _notify_skew_giveup(response_dir: Path, boot_generation: int, reexecs: int) -> None:
    try:
        from sase.notifications.senders import notify_workflow_complete

        notify_workflow_complete(
            sender="launch.admission",
            cl_name=None,
            success=False,
            notes=[
                "Launch admission coordinator is stuck on pre-swap code",
                f"bundle `{response_dir}` saw `newer_schema` {reexecs} times "
                f"with no swap-generation change from {boot_generation}; "
                "exiting without cancelling so typed recovery can resume it",
            ],
            tags=["launch"],
        )
    except Exception:
        return


def _wait_for_start_ack(
    started: Path,
    child: subprocess.Popen[bytes],
    *,
    previous: bytes | None = None,
) -> str | None:
    deadline = time.monotonic() + START_ACK_TIMEOUT_SECONDS
    while True:
        if _start_ack_is_new(started, previous):
            return None
        if child.poll() is not None:
            return "launch admission coordinator exited without acknowledging startup"
        if time.monotonic() >= deadline:
            return (
                "launch admission coordinator did not acknowledge startup "
                f"within {START_ACK_TIMEOUT_SECONDS:g}s"
            )
        time.sleep(_ACK_POLL_SECONDS)


def _start_ack_is_new(started: Path, previous: bytes | None) -> bool:
    if not started.is_file():
        return False
    try:
        current = started.read_bytes()
    except OSError:
        return False
    if previous is None:
        return True
    return current != previous


def _terminate(child: subprocess.Popen[bytes]) -> None:
    if child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=_PID_WAIT_SECONDS)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait(timeout=1.0)


if __name__ == "__main__":
    raise SystemExit(main())
