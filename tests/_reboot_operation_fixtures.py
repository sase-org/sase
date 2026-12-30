"""The machines that a planned restart begins on, and what must be left of them."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.agent.hijack import ledger
from sase.agent.user_kill import AgentTerminationResult
from sase.reboot import successor
from sase.reboot.facts import read_claims
from sase.reboot.operation_models import RebootResult
from tests._reboot_helpers import Agents, Machine
from tests._reboot_operation_helpers import World
from tests.test_reboot_successor import Paused, _same_boot
from tests.workspace_provider.test_rescue._helpers import init_repo, redirect_state


@pytest.fixture
def empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """A machine without agents of its own."""
    redirect_state(tmp_path, monkeypatch)
    machine = Machine(monkeypatch)
    machine.restart("a")
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    return World(machine)


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paused:
    """One agent that works, and that can be continued for real."""
    work = _same_boot(tmp_path, monkeypatch)
    monkeypatch.setattr(
        successor, "RecoveryDeps", lambda: replace(work.txn.deps(), load_subject=None)
    )
    create = ledger.create_record

    def note_id(record: dict[str, Any]) -> dict[str, Any]:
        work.txn.hijack_id = record["hijack_id"]
        return create(record)

    monkeypatch.setattr(ledger, "create_record", note_id)
    return work


@pytest.fixture
def world(work: Paused) -> World:
    return World(work.machine)


def reboots(world: World) -> None:
    """Let the machine come back as soon as it is told to go down."""
    world.on_order = lambda: world.machine.boot("b", after=30)


def untouched(work: Paused) -> bool:
    (claim,) = read_claims(work.turn.project_file)
    return (
        claim.to_line().strip() == work.turn.claim
        and not ledger.list_active_records()
        and not work.txn.provider_calls
    )


def called_off(world: World, result: RebootResult) -> None:
    """Nothing is left over, and nothing was ordered."""
    assert result.started and result.settled, result
    assert world.record_state() == "canceled"
    assert world.helper.orders == 0 and not world.helper.alive
    assert world.holds() == []
    record = world.machine.state().record
    assert record and record["note"] == result.reason
    # The helper lost its pipe before anything was undone.
    assert "disarm:canceling" not in world.log


def interrupt() -> None:
    raise KeyboardInterrupt


class _Fleet:
    def __init__(self) -> None:
        self.live: dict[int, str] = {}
        self.stopped: list[int] = []
        self.on_stop: Callable[[int], object] = lambda pid: None
        self.start: Callable[[int], Path]


def start_fleet(
    world: World, root: Path, monkeypatch: pytest.MonkeyPatch, count: int
) -> _Fleet:
    """Start agents with their own workspaces. Only their processes are made up."""
    fleet = _Fleet()
    monkeypatch.setattr(
        "sase.agent.process_tree.process_is_running",
        lambda pid: pid in fleet.live or pid == os.getpid(),
    )
    monkeypatch.setattr(
        "sase.reboot._facts_reader.process_identity_token", lambda pid: fleet.live[pid]
    )
    monkeypatch.setattr(
        "sase.agent.user_kill.surviving_agent_processes",
        lambda pid, **kw: (pid,) if pid in fleet.live else (),
    )

    def terminate(pid: int, **kw: Any) -> AgentTerminationResult:
        fleet.on_stop(pid)
        fleet.stopped.append(pid)
        del fleet.live[pid]
        return AgentTerminationResult(True, "killed", pid, pid)

    monkeypatch.setattr("sase.agent.user_kill.terminate_agent_processes", terminate)

    def start(number: int) -> Path:
        home = root / f"agent-{number}"
        home.mkdir()
        agents = Agents(world.machine, home)
        agents._count = number * 10
        init_repo(agents.workspace)
        (agents.workspace / "unsaved").write_text("keep this")
        pid = 500 + number
        fleet.live[pid] = f"a:{1001 + number * 10}"
        return agents.working(
            f"worker-{number}",
            model="opus",
            llm_provider="claude",
            workspace_dir=str(agents.workspace),
            workspace=number,
            pid=pid,
        )

    fleet.start = start
    for number in range(1, count + 1):
        start(number)
    return fleet
