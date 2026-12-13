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
from sase.agent.launch_admission_store import live_coordinator_pid
from sase.agent.launch_request_types import LaunchRequestError
from sase.detach_scope import detach_scope

_ACK_POLL_SECONDS = 0.05
_PID_WAIT_SECONDS = 5.0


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
    cancelled = install_coordinator_signal_flag()
    run_coordinator_in_bundle(response_dir, cancelled=cancelled)
    return 0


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
