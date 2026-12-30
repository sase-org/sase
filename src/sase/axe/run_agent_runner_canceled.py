"""End a run before it starts because a person canceled its bead."""

from __future__ import annotations

from pathlib import Path

from sase.agent.bead_cancel import CANCELED_START_OUTCOME, canceled_start
from sase.axe.run_agent_runner_bootstrap import RunnerBootstrap
from sase.axe.run_agent_runner_not_started import end_not_started
from sase.axe.run_agent_runner_state import RunnerRunState


def end_canceled_start(
    state: RunnerRunState,
    bootstrap: RunnerBootstrap,
    *,
    beads_dir: Path | None = None,
) -> bool:
    """End *state*'s run as stopped if its bead was canceled; return whether it was.

    Pass *beads_dir* to read another store than the project's usual one.
    """
    canceled = canceled_start(state.artifacts_dir, beads_dir=beads_dir)
    if canceled is None:
        return False
    end_not_started(
        state, bootstrap, outcome=CANCELED_START_OUTCOME, reason=canceled.reason
    )
    return True


__all__ = ["end_canceled_start"]
