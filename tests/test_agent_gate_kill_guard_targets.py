"""Real-process tests: kills aimed at a gate-owned process or a gate row.

A row that merely points at a gate-owned process is refused, an explicit kill
of the gate stops only its own decision tree, and a gate member's kill never
sweeps its creator. Each test starts its own throwaway processes.
"""

from __future__ import annotations

import json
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
    launch_gate_tree,
    no_holders,
    start_sleeper,
    write_gate_meta,
)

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
        lambda _table=None: {tree.decision: GATE_ID},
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
    from sase.agent._user_kill_intent import user_kill_intent_path

    assert not user_kill_intent_path(row_dir).exists()
    assert all(alive({"creator": tree.creator, **tree.gate_owned}).values())


def test_gate_skip_preserves_an_existing_hijack_intent(
    tmp_path: Path,
    scratch_key: str,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agent._user_kill_intent import (
        user_kill_intent_path,
        write_user_kill_intent,
    )

    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=None)
    row_dir = tmp_path / "hijack-row"
    marker = write_user_kill_intent(
        row_dir,
        pid=tree.decision,
        source="hijack",
        mode="hijack",
        hijack_id="keep-work-1",
    )
    assert marker is not None
    before = marker.read_bytes()
    monkeypatch.setattr(
        "sase.agent.gate_kill_guard._load_gate_decision_holders",
        lambda _table=None: {tree.decision: GATE_ID},
    )

    result = request_user_kill(
        tree.decision, artifacts_dir=row_dir, source="ace_tui", wait=False
    )

    assert result.status == "gate_protected"
    assert user_kill_intent_path(row_dir).read_bytes() == before
    assert alive({"creator": tree.creator, **tree.gate_owned}) == {
        "creator": True,
        "decision": True,
        "option": True,
        "followup": True,
    }


def test_durable_termination_skip_does_not_write_kill_intent(
    tmp_path: Path,
    scratch_key: str,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace

    from sase.ace.tui.actions.agents._kill_termination import _terminate_one
    from sase.agent._user_kill_intent import user_kill_intent_path

    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=None)
    monkeypatch.setattr(
        "sase.agent.gate_kill_guard._load_gate_decision_holders",
        lambda _table=None: {tree.decision: GATE_ID},
    )
    row_dir = tmp_path / "durable-row"
    agent = SimpleNamespace(
        pid=tree.decision,
        artifacts_dir=str(row_dir),
        get_artifacts_dir=lambda: str(row_dir),
        display_name="ordinary-row",
    )

    result = _terminate_one(agent)  # type: ignore[arg-type]

    assert result.status == "gate_protected"
    assert not user_kill_intent_path(row_dir).exists()
    assert process_is_running(tree.decision)


def test_a_marked_option_command_root_is_gate_protected(
    tmp_path: Path, scratch_key: str, reap: list[int]
) -> None:
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=GATE_ID)

    result = terminate_agent_processes(
        tree.option,
        artifacts_dir=tmp_path / "some-other-agent",
        grace_seconds=0.3,
        registry_fn=no_registry,
        gate_holders_fn=no_holders,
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
    write_gate_meta(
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
    write_gate_meta(other_gate, gate_id="another-gate")

    result = terminate_agent_processes(
        tree.decision,
        artifacts_dir=other_gate,
        grace_seconds=0.3,
        registry_fn=no_registry,
        gate_holders_fn=no_holders,
    )

    assert result.status == "gate_protected"
    assert all(alive(tree.gate_owned).values())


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
    write_gate_meta(gate_dir, gate_state="pending", launch_scratch_key=scratch_key)

    result = terminate_agent_processes(
        decoy,
        artifacts_dir=gate_dir,
        grace_seconds=0.3,
        registry_fn=no_registry,
        gate_holders_fn=no_holders,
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
