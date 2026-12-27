"""An agent's hold outlives a restart that brings the agent back, but not its TTL."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from sase.agent._user_kill_intent import write_user_kill_intent
from sase.core.agent_hold_facade import (
    active_agent_hold_records,
    agent_armer_wire_for_artifacts,
    arm_agent_hold,
)
from sase.core.process_identity import process_identity_token
from tests._reboot_helpers import Agents, Machine, change_json

#: No process has this PID, whatever the machine is doing.
DEAD_PID = 2**22 + 7


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Machine:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    machine = Machine(monkeypatch)
    machine.restart("a")
    machine.now += 3600
    return machine


@pytest.fixture
def armer(machine: Machine, tmp_path: Path) -> Path:
    """An agent that waits, holds new agents back, and is cut off by a restart."""
    waiting = Agents(machine, tmp_path).waiting("armer", pid=DEAD_PID)
    arm_agent_hold(
        armer=agent_armer_wire_for_artifacts(str(waiting)),
        future=True,
        scope="host",
        ttl_seconds=3600.0,
        now=machine.now,
    )
    machine.boot("b", after=60)
    return waiting


def _expiries(machine: Machine, *, after: float = 0.0) -> list[float]:
    holds = active_agent_hold_records((), now=machine.now + after)
    return [hold["expires_at"] for hold in holds]


def test_the_hold_of_a_returning_agent_keeps_its_own_end(
    machine: Machine, armer: Path
) -> None:
    armed_until = _expiries(machine)
    assert len(armed_until) == 1
    machine.scan()
    assert _expiries(machine) == armed_until

    # It is back with a new PID, which the hold has never heard of.
    change_json(
        armer / "agent_meta.json",
        lambda meta: meta.update(
            pid=os.getpid(), process_identity=process_identity_token(os.getpid())
        ),
    )
    assert _expiries(machine) == armed_until
    assert _expiries(machine, after=3600.0) == []


@pytest.mark.parametrize("trouble", ["stopped", "unreadable", "no-account"])
def test_the_hold_of_anybody_else_ends(
    machine: Machine, armer: Path, trouble: str
) -> None:
    if trouble == "stopped":
        write_user_kill_intent(armer, pid=DEAD_PID, source="test")
    elif trouble == "unreadable":
        machine.store.path.write_text("not json", encoding="utf-8")
    else:
        machine.store.path.unlink()

    assert _expiries(machine) == []
