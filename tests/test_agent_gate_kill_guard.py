"""Real-process tests: killing a gate's creator spares the gate's processes.

Each test starts its own throwaway processes. None signals a real agent, proc,
or gate on the host. Kills aimed at the gate itself live in
``test_agent_gate_kill_guard_targets.py``; the ownership predicate behind the
guard lives in ``test_agent_gate_kill_guard_ownership.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agent._user_kill_request import request_user_kill
from sase.agent._user_kill_tree import terminate_agent_processes
from sase.agent.process_tree import process_is_running

from tests._agent_process_tree_helpers import (
    no_registry,
    reap as reap,
    scratch_key as scratch_key,
    wait_until_gone,
    write_meta,
)
from tests._gate_kill_guard_helpers import (
    GATE_ID,
    alive,
    launch_creator_with_marked_child,
    launch_gate_tree,
    no_holders,
    start_sleeper,
)


def test_creator_termination_spares_a_marked_decision_tree(
    tmp_path: Path, scratch_key: str, reap: list[int]
) -> None:
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=GATE_ID)
    creator_dir = tmp_path / "creator"
    write_meta(creator_dir, tree.creator, launch_scratch_key=scratch_key)

    result = terminate_agent_processes(
        tree.creator,
        artifacts_dir=creator_dir,
        grace_seconds=0.3,
        registry_fn=no_registry,
        gate_holders_fn=no_holders,
    )

    assert result.success is True
    wait_until_gone(tree.creator)
    assert alive(tree.gate_owned) == {
        "decision": True,
        "option": True,
        "followup": True,
    }


def test_creator_termination_spares_a_recorded_decision_without_marker(
    tmp_path: Path, scratch_key: str, reap: list[int]
) -> None:
    """A legacy decision run carries only the creator's key; its record saves it."""
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=None)
    creator_dir = tmp_path / "creator"
    write_meta(creator_dir, tree.creator, launch_scratch_key=scratch_key)

    result = terminate_agent_processes(
        tree.creator,
        artifacts_dir=creator_dir,
        grace_seconds=0.3,
        registry_fn=no_registry,
        gate_holders_fn=lambda: {tree.decision: GATE_ID},
    )

    assert result.success is True
    wait_until_gone(tree.creator)
    assert alive(tree.gate_owned) == {
        "decision": True,
        "option": True,
        "followup": True,
    }


def test_immediate_creator_kill_spares_the_gate_tree(
    tmp_path: Path,
    scratch_key: str,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.agent.gate_kill_guard._load_gate_decision_holders", no_holders
    )
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=GATE_ID)
    creator_dir = tmp_path / "creator"
    write_meta(creator_dir, tree.creator, launch_scratch_key=scratch_key)

    result = request_user_kill(
        tree.creator, artifacts_dir=creator_dir, source="test", wait=False
    )

    assert result.status == "killed"
    wait_until_gone(tree.creator)
    assert all(alive(tree.gate_owned).values())


def test_immediate_kill_signals_the_group_around_a_gate_owned_member(
    tmp_path: Path,
    scratch_key: str,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.agent.gate_kill_guard._load_gate_decision_holders", no_holders
    )
    pids = launch_creator_with_marked_child(
        tmp_path, reap, creator_key=scratch_key, gate_id=GATE_ID
    )
    creator_dir = tmp_path / "creator"
    write_meta(creator_dir, pids["creator"], launch_scratch_key=scratch_key)

    result = request_user_kill(
        pids["creator"], artifacts_dir=creator_dir, source="test", wait=False
    )

    assert result.status == "killed"
    wait_until_gone(pids["creator"])
    assert process_is_running(pids["marked"])


def test_immediate_group_signal_does_not_reach_a_gate_sibling(
    tmp_path: Path,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A gate can share the creator's process group without being its child."""
    import os
    import subprocess
    import sys

    from sase.env_contracts import SASE_GATE_RUN_ID_ENV
    from tests._agent_process_tree_helpers import SLEEPER, wait_for_files

    monkeypatch.setattr(
        "sase.agent.gate_kill_guard._load_gate_decision_holders", no_holders
    )
    ready = tmp_path / "siblings"
    ready.mkdir()
    leader = subprocess.Popen(
        [sys.executable, "-c", SLEEPER.format(setup="pass"), str(ready / "leader")],
        process_group=0,
    )
    reap.append(leader.pid)
    wait_for_files(ready, ("leader",))
    gate = subprocess.Popen(
        [sys.executable, "-c", SLEEPER.format(setup="pass"), str(ready / "gate")],
        env={**os.environ, SASE_GATE_RUN_ID_ENV: GATE_ID},
        process_group=leader.pid,
    )
    reap.append(gate.pid)
    wait_for_files(ready, ("gate",))
    calls: list[tuple[int, int]] = []

    def recording_killpg(pgid: int, sig: int) -> None:
        calls.append((pgid, sig))
        os.killpg(pgid, sig)

    result = request_user_kill(
        leader.pid,
        artifacts_dir=tmp_path / "ordinary-row",
        source="test",
        wait=False,
        killpg=recording_killpg,
    )

    assert result.status == "killed"
    assert calls == []
    wait_until_gone(leader.pid)
    assert process_is_running(gate.pid)


def test_durable_termination_does_not_escalate_to_a_gate_sibling(
    tmp_path: Path,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The durable sweep also checks non-descendant process-group members."""
    import os
    import subprocess
    import sys

    from sase.env_contracts import SASE_GATE_RUN_ID_ENV
    from tests._agent_process_tree_helpers import SLEEPER, wait_for_files

    monkeypatch.setattr(
        "sase.agent.gate_kill_guard._load_gate_decision_holders", no_holders
    )
    ready = tmp_path / "durable-siblings"
    ready.mkdir()
    leader = subprocess.Popen(
        [sys.executable, "-c", SLEEPER.format(setup="pass"), str(ready / "leader")],
        process_group=0,
    )
    reap.append(leader.pid)
    wait_for_files(ready, ("leader",))
    write_meta(tmp_path / "leader-row", leader.pid)
    gate = subprocess.Popen(
        [sys.executable, "-c", SLEEPER.format(setup="pass"), str(ready / "gate")],
        env={**os.environ, SASE_GATE_RUN_ID_ENV: GATE_ID},
        process_group=leader.pid,
    )
    reap.append(gate.pid)
    wait_for_files(ready, ("gate",))

    result = terminate_agent_processes(
        leader.pid,
        artifacts_dir=tmp_path / "leader-row",
        grace_seconds=0.3,
        registry_fn=no_registry,
        gate_holders_fn=no_holders,
    )

    assert result.success is True
    wait_until_gone(leader.pid)
    assert process_is_running(gate.pid)


def test_wait_kill_spares_a_gate_owned_member_of_the_creator_group(
    tmp_path: Path,
    scratch_key: str,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.agent.gate_kill_guard._load_gate_decision_holders", no_holders
    )
    pids = launch_creator_with_marked_child(
        tmp_path, reap, creator_key=scratch_key, gate_id=GATE_ID
    )
    creator_dir = tmp_path / "creator"
    write_meta(creator_dir, pids["creator"], launch_scratch_key=scratch_key)

    result = request_user_kill(
        pids["creator"],
        artifacts_dir=creator_dir,
        source="test",
        wait=True,
        grace_seconds=0.3,
    )

    assert result.success is True
    wait_until_gone(pids["creator"])
    assert process_is_running(pids["marked"])


def test_a_supervisor_fronting_a_decision_run_is_never_stopped(
    tmp_path: Path, scratch_key: str, reap: list[int]
) -> None:
    """A pre-marker answer proc's supervisor still carries the creator's key."""
    from sase.agent.process_registry import ProcessRegistry, RegisteredSupervisor

    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=None)
    ready = tmp_path / "supervisor"
    ready.mkdir()
    supervisor = start_sleeper(
        ready, "supervisor", reap, SASE_LAUNCH_SCRATCH_KEY=scratch_key
    )
    stops: list[str] = []
    registry = ProcessRegistry(
        supervisors=(
            RegisteredSupervisor(
                "proc gate-answer",
                frozenset({supervisor, tree.decision}),
                lambda: stops.append("stopped"),
            ),
        )
    )
    creator_dir = tmp_path / "creator"
    write_meta(creator_dir, tree.creator, launch_scratch_key=scratch_key)

    result = terminate_agent_processes(
        tree.creator,
        artifacts_dir=creator_dir,
        grace_seconds=0.3,
        registry_fn=lambda _pid: registry,
        gate_holders_fn=lambda: {tree.decision: GATE_ID},
    )

    assert result.success is True
    wait_until_gone(tree.creator)
    assert stops == []
    assert process_is_running(supervisor)
    assert all(alive(tree.gate_owned).values())
