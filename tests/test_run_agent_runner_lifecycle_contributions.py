"""When ``finalize_runner_shutdown`` saves what a bead follower did."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from sase.agent._user_kill_intent import write_user_kill_intent
from sase.axe import _run_agent_runner_shutdown_finalize as shutdown
from sase.axe.run_agent_runner_lifecycle import finalize_runner_shutdown
from sase.core.dismissed_agent_completion import GATE_OUTCOME, MONITOR_OUTCOME
from tests._run_agent_runner_lifecycle_helpers import (
    make_context,
    make_deps,
    make_state,
)


@pytest.fixture
def saved(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(shutdown, "save_after_exit", calls.append)
    return calls


@pytest.mark.parametrize(
    ("outcome", "saves"),
    [
        ("completed", True),
        ("failed", True),
        (None, True),
        (MONITOR_OUTCOME, False),
        (GATE_OUTCOME, False),
        ("hijacked", False),
    ],
)
def test_only_the_last_turn_saves(
    tmp_path: Path, saved: list[str], outcome: str | None, saves: bool
) -> None:
    finalize_runner_shutdown(
        context=make_context(tmp_path, is_home_mode=True),
        state=make_state(exec_outcome=outcome, suppress_completion_notification=True),
        deps=make_deps(),
    )

    assert len(saved) == saves


@pytest.mark.parametrize("asked", [True, False])
def test_a_stopped_agent_saves_and_a_cut_off_one_does_not(
    tmp_path: Path, saved: list[str], asked: bool
) -> None:
    if asked:
        write_user_kill_intent(tmp_path, pid=1, source="test")

    finalize_runner_shutdown(
        context=make_context(tmp_path, is_home_mode=True),
        state=make_state(error_summary=None, suppress_completion_notification=True),
        deps=make_deps(was_killed=MagicMock(return_value=True)),
    )

    # A cut-off run is started again, so its agent has not ended.
    assert len(saved) == asked
