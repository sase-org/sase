"""Looks, signals and assertions for the bead stop runner tests."""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest

from sase.agent import user_kill
from sase.agent.bead_stop import (
    BeadAgent,
    StopResult,
    find_targets,
    inspect_bead_agents,
)
from sase.agent.bead_stop.targets import TurnTarget
from sase.agent.process_tree import process_is_running
from sase.agent.user_kill import has_user_kill_intent
from tests._bead_cancel_helpers import PROJECT, read_json
from tests._bead_stop_save_helpers import Worker


@pytest.fixture(autouse=True)
def short_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kill after a moment. Only a process that ignores SIGTERM notices."""
    monkeypatch.setattr(user_kill, "DEFAULT_TERMINATE_GRACE_SECONDS", 1.0)


def target_of(bead_id: str, turn: str) -> TurnTarget:
    [target] = [
        target
        for target in find_targets(PROJECT, [bead_id]).targets
        if target.turn.identity.artifacts_dir == turn
    ]
    return target


def look(bead_id: str, turn: str) -> BeadAgent:
    [agent] = [
        agent
        for agent in inspect_bead_agents(PROJECT, [bead_id]).agents
        if agent.key == turn
    ]
    return agent


def assert_stopped(bead_id: str, turn: str, result: StopResult) -> None:
    """Assert that every record agrees that the cancel stopped the turn."""
    assert (result.outcome, result.survivor_pids) == ("stopped", ()), result
    done = read_json(turn, "done.json")
    assert done["outcome"] == "stopped"
    assert f"bead {bead_id} was canceled" in done["stop_reason"]
    assert "error" not in done
    report = inspect_bead_agents(PROJECT, [bead_id])
    assert not report.remaining
    assert look(bead_id, turn).outcome == "stopped"


@pytest.fixture(name="signals")
def recorded_signals(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """Record every signal that is sent, and still send it."""
    sent: list[tuple[int, int]] = []
    real_kill, real_killpg = os.kill, os.killpg

    def record(send: Callable[[int, int], None]) -> Callable[[int, int], None]:
        def sender(pid: int, sig: int) -> None:
            if sig:
                sent.append((pid, sig))
            send(pid, sig)

        return sender

    monkeypatch.setattr(os, "kill", record(real_kill))
    monkeypatch.setattr(os, "killpg", record(real_killpg))
    return sent


def assert_untouched(worker: Worker, signals: list[tuple[int, int]]) -> None:
    assert signals == [] and process_is_running(worker.pid)
    assert not has_user_kill_intent(worker.turn)
    assert worker.claim is not None and not worker.claim.pinned
    assert not (Path(worker.turn) / "done.json").exists()
