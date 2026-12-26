"""What a runner does when it is told to exit and nobody asked for it.

:mod:`sase.agent.cut_off` says why such a run leaves its records alone.
"""

from __future__ import annotations

import os
import signal
import sys
from typing import Any

from sase.agent.cut_off import (
    CutOffRun,
    save_cut_off_note,
    stop_was_requested,
    turn_has_outcome,
)
from sase.axe._run_agent_runner_shutdown_types import (
    RunnerShutdownContext,
    RunnerShutdownState,
)
from sase.axe.runner_signals import killed_at
from sase.core.process_identity import process_identity_token


class RunCutOff(SystemExit):
    """Ends a run that was cut off, before anything records a result for it."""

    def __init__(self, turn_dir: str) -> None:
        super().__init__(128 + signal.SIGTERM)
        self.turn_dir = turn_dir


def leave_if_cut_off(turn_dir: str, artifacts_dir: str) -> None:
    """End a run that was signalled, unless somebody asked for its stop."""
    if not stop_was_requested(turn_dir, artifacts_dir):
        raise RunCutOff(turn_dir)


def was_cut_off(context: RunnerShutdownContext, state: RunnerShutdownState) -> bool:
    """Return whether the signal that ends this run cut it off.

    A turn that already has its result was not cut off, only its cleanup was.
    """
    turn_dir = state.current_artifacts_dir or context.artifacts_dir
    return not stop_was_requested(
        turn_dir, context.artifacts_dir
    ) and not turn_has_outcome(turn_dir)


def leave_cut_off_run(
    context: RunnerShutdownContext,
    state: RunnerShutdownState,
    *,
    evidence: dict[str, Any] | None,
) -> None:
    """Exit with every record and claim in place, and note why."""
    pid = os.getpid()
    save_cut_off_note(
        CutOffRun(
            project_file=context.project_file,
            artifacts_dir=context.artifacts_dir,
            turn_dir=state.current_artifacts_dir or context.artifacts_dir,
            cl_name=context.cl_name,
            pid=pid,
            process_identity=process_identity_token(pid),
            signalled_at=killed_at(),
            evidence=evidence,
            auto_dismiss=bool(os.environ.get("SASE_AGENT_AUTO_DISMISS")),
        )
    )
    print(
        "Nobody asked for this stop, so the agent's records and claims stay as "
        "they are. SASE settles them if the machine does not restart.",
        file=sys.stderr,
        flush=True,
    )


__all__ = ["RunCutOff", "leave_cut_off_run", "leave_if_cut_off", "was_cut_off"]
