"""Real-process tests: gate-owned processes survive kills that target others.

Each test starts its own throwaway processes. None signals a real agent, proc,
or gate on the host.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.agent._user_kill_request import request_user_kill
from sase.agent._user_kill_tree import terminate_agent_processes
from sase.agent.gate_kill_guard import GateKillGuard
from sase.agent.process_tree import process_is_running, read_process_table
from sase.core.process_identity import process_identity_token

from tests._agent_process_tree_helpers import (
    no_registry,
    reap as reap,
    scratch_key as scratch_key,
    wait_until_gone,
    write_meta,
)
from tests._gate_kill_guard_helpers import (
    launch_creator_with_marked_child,
    launch_gate_tree,
    start_sleeper,
)

GATE_ID = "gate-kill-guard-1"


def _alive(pids: dict[str, int]) -> dict[str, bool]:
    return {name: process_is_running(pid) for name, pid in pids.items()}


def _no_holders() -> dict[int, str]:
    return {}


def _write_gate_meta(
    artifacts_dir: Path,
    *,
    gate_id: str = GATE_ID,
    decision_pid: int | None = None,
    command_pid: int | None = None,
    **extra: object,
) -> None:
    artifacts_dir.mkdir(parents=True, exist_ok=True)
    meta: dict[str, object] = {
        "name": "lane--gate",
        "agent_session": "lane",
        "agent_session_role": "gate",
        "turn_kind": "gate",
        "gate_id": gate_id,
        "gate_state": "settling",
        **extra,
    }
    if decision_pid is not None:
        meta["gate_decision_pid"] = decision_pid
        meta["gate_decision_identity"] = process_identity_token(decision_pid)
    if command_pid is not None:
        # ``on_process_state`` overwrites pid/process_identity with the
        # running option command; the decision run is only in gate_decision_*.
        meta["pid"] = command_pid
        meta["process_identity"] = process_identity_token(command_pid)
    (artifacts_dir / "agent_meta.json").write_text(json.dumps(meta))


# --- creator kills never reach the gate's tree -------------------------------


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
        gate_holders_fn=_no_holders,
    )

    assert result.success is True
    wait_until_gone(tree.creator)
    assert _alive(tree.gate_owned) == {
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
    assert _alive(tree.gate_owned) == {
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
        "sase.agent.gate_kill_guard._load_gate_decision_holders", _no_holders
    )
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=GATE_ID)
    creator_dir = tmp_path / "creator"
    write_meta(creator_dir, tree.creator, launch_scratch_key=scratch_key)

    result = request_user_kill(
        tree.creator, artifacts_dir=creator_dir, source="test", wait=False
    )

    assert result.status == "killed"
    wait_until_gone(tree.creator)
    assert all(_alive(tree.gate_owned).values())


def test_immediate_kill_signals_the_group_around_a_gate_owned_member(
    tmp_path: Path,
    scratch_key: str,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.agent.gate_kill_guard._load_gate_decision_holders", _no_holders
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


def test_wait_kill_spares_a_gate_owned_member_of_the_creator_group(
    tmp_path: Path,
    scratch_key: str,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.agent.gate_kill_guard._load_gate_decision_holders", _no_holders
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


# --- a gate-owned root is refused --------------------------------------------


@pytest.mark.parametrize("wait", [False, True])
def test_a_row_whose_pid_is_a_gate_holder_is_gate_protected(
    tmp_path: Path,
    scratch_key: str,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
    wait: bool,
) -> None:
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=None)
    monkeypatch.setattr(
        "sase.agent.gate_kill_guard._load_gate_decision_holders",
        lambda: {tree.decision: GATE_ID},
    )
    row_dir = tmp_path / "claim-row"  # what a claim-derived row would point at

    result = request_user_kill(
        tree.decision,
        artifacts_dir=row_dir,
        source="test",
        wait=wait,
        grace_seconds=0.3,
    )

    assert result.status == "gate_protected"
    assert result.success is True
    assert all(_alive({"creator": tree.creator, **tree.gate_owned}).values())


def test_a_marked_option_command_root_is_gate_protected(
    tmp_path: Path, scratch_key: str, reap: list[int]
) -> None:
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=GATE_ID)

    result = terminate_agent_processes(
        tree.option,
        artifacts_dir=tmp_path / "some-other-agent",
        grace_seconds=0.3,
        registry_fn=no_registry,
        gate_holders_fn=_no_holders,
    )

    assert result.status == "gate_protected"
    assert process_is_running(tree.option)


# --- the explicit gate kill --------------------------------------------------


def test_explicit_gate_kill_stops_the_decision_tree_and_nothing_else(
    tmp_path: Path, scratch_key: str, reap: list[int]
) -> None:
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=GATE_ID)
    gate_dir = tmp_path / "gate"
    # A legacy gate meta still records the creator's launch scratch key.
    _write_gate_meta(
        gate_dir,
        decision_pid=tree.decision,
        command_pid=tree.option,
        launch_scratch_key=scratch_key,
    )

    result = terminate_agent_processes(
        tree.decision,
        artifacts_dir=gate_dir,
        grace_seconds=0.3,
        registry_fn=no_registry,
        gate_holders_fn=lambda: {tree.decision: GATE_ID},
    )

    assert result.success is True, result
    wait_until_gone(tree.decision, tree.option)
    assert process_is_running(tree.creator)
    assert process_is_running(tree.followup)


def test_another_gates_kill_does_not_reach_this_gate(
    tmp_path: Path, scratch_key: str, reap: list[int]
) -> None:
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=GATE_ID)
    other_gate = tmp_path / "other-gate"
    _write_gate_meta(other_gate, gate_id="another-gate")

    result = terminate_agent_processes(
        tree.decision,
        artifacts_dir=other_gate,
        grace_seconds=0.3,
        registry_fn=no_registry,
        gate_holders_fn=_no_holders,
    )

    assert result.status == "gate_protected"
    assert all(_alive(tree.gate_owned).values())


def test_follow_up_agents_own_kill_still_works(
    tmp_path: Path, scratch_key: str, reap: list[int]
) -> None:
    tree = launch_gate_tree(
        tmp_path,
        reap,
        creator_key=scratch_key,
        gate_id=GATE_ID,
        followup_key="followup-key-own",
    )
    followup_dir = tmp_path / "followup"
    write_meta(followup_dir, tree.followup, launch_scratch_key="followup-key-own")

    result = terminate_agent_processes(
        tree.followup,
        artifacts_dir=followup_dir,
        grace_seconds=0.3,
        registry_fn=no_registry,
        gate_holders_fn=lambda: {tree.decision: GATE_ID},
    )

    assert result.success is True
    assert result.status != "gate_protected"
    wait_until_gone(tree.followup)
    assert process_is_running(tree.decision)
    assert process_is_running(tree.option)
    assert process_is_running(tree.creator)


# --- gate members never sweep their creator ----------------------------------


def test_legacy_gate_member_scratch_key_never_sweeps_the_creator(
    tmp_path: Path, scratch_key: str, reap: list[int]
) -> None:
    ready = tmp_path / "ready"
    ready.mkdir()
    creator = start_sleeper(ready, "creator", reap, SASE_LAUNCH_SCRATCH_KEY=scratch_key)
    decoy = start_sleeper(ready, "decoy", reap)
    gate_dir = tmp_path / "gate"
    _write_gate_meta(gate_dir, gate_state="pending", launch_scratch_key=scratch_key)

    result = terminate_agent_processes(
        decoy,
        artifacts_dir=gate_dir,
        grace_seconds=0.3,
        registry_fn=no_registry,
        gate_holders_fn=_no_holders,
    )

    assert result.success is True
    wait_until_gone(decoy)
    assert process_is_running(creator)


def test_gate_member_does_not_record_the_creator_scratch_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.gate_turn.member import create_gate_turn_member
    from sase.notification_gates.model_turn import GateTurnSpec

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    turn = GateTurnSpec.from_mapping(
        {"pending_status": "GATE", "settled_status": "GATED"},
        branches=(("go",),),
    )

    artifacts_dir = create_gate_turn_member(
        "proj",
        {
            "name": "lane--0",
            "agent_session": "lane",
            "model": "gpt-5",
            "launch_scratch_key": "creator-key",
        },
        lane="lane",
        suffix="--gate",
        prev_artifacts_timestamp="20260812120000",
        workspace_num=None,
        gate_id=GATE_ID,
        gate_kind="custom",
        label="Deploy",
        reason="wait",
        creator_agent="lane--0",
        timeout_seconds=60.0,
        request_fingerprint=None,
        turn=turn,
    )

    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())
    assert meta["agent_session_role"] == "gate"
    assert "launch_scratch_key" not in meta


# --- the ownership predicate --------------------------------------------------


def test_ownership_is_inherited_but_stops_at_a_separate_launch(
    tmp_path: Path, scratch_key: str, reap: list[int]
) -> None:
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=None)
    guard = GateKillGuard(
        read_process_table(), holders={tree.decision: GATE_ID}, target_gate_id=None
    )

    assert guard.protects(tree.decision)
    assert guard.protects(tree.option)
    assert not guard.protects(tree.followup)
    assert not guard.protects(tree.creator)


def test_the_target_gate_is_exempt(
    tmp_path: Path, scratch_key: str, reap: list[int]
) -> None:
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=GATE_ID)
    table = read_process_table()

    assert GateKillGuard(table, holders={}, target_gate_id=None).protects(tree.option)
    assert not GateKillGuard(table, holders={}, target_gate_id=GATE_ID).protects(
        tree.option
    )


def test_decision_holders_come_from_live_ace_gate_claims(
    tmp_path: Path,
    scratch_key: str,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agent.gate_kill_guard import _load_gate_decision_holders

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=None)
    project_dir = tmp_path / ".sase" / "projects" / "myproj"
    runs = project_dir / "artifacts" / "ace-run"
    # Settling gate: its claim moved from the creator onto the decision run.
    _write_gate_meta(
        runs / "20260510130001",
        gate_id="settling-gate",
        gate_creator_claim_pid=tree.creator,
    )
    # Pending gate: its claim pid is still the creator's.
    _write_gate_meta(
        runs / "20260510130002",
        gate_id="pending-gate",
        gate_state="pending",
        gate_creator_claim_pid=tree.creator,
    )
    # Release-policy gate with no claim of its own, recorded decision only.
    _write_gate_meta(
        runs / "20260510130003",
        gate_id="recorded-gate",
        decision_pid=tree.option,
    )
    (project_dir / "myproj.sase").write_text(
        "# Test Project\n\nRUNNING:\n"
        f"  #1 | {tree.decision} | ace-gate | feature_x | 20260510130001\n"
        f"  #2 | {tree.creator} | ace-gate | feature_y | 20260510130002\n"
        f"  #3 | {tree.creator} | ace-gate | feature_z | 20260510130003\n"
        "\nNAME: feature_x\nSTATUS: Ready\n"
    )

    holders = _load_gate_decision_holders()

    assert holders == {tree.decision: "settling-gate", tree.option: "recorded-gate"}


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
    assert all(_alive(tree.gate_owned).values())
