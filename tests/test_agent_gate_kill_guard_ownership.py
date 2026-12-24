"""Real-process tests: which processes the kill guard treats as gate-owned.

Covers the ``GateKillGuard`` predicate and the live decision holders it is
built from. Each test starts its own throwaway processes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.agent.gate_kill_guard import GateKillGuard
from sase.agent.process_tree import read_process_table

from tests._agent_process_tree_helpers import (
    reap as reap,
    scratch_key as scratch_key,
)
from tests._gate_kill_guard_helpers import (
    GATE_ID,
    launch_gate_tree,
    write_gate_meta,
)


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
    write_gate_meta(
        runs / "20260510130001",
        gate_id="settling-gate",
        gate_creator_claim_pid=tree.creator,
    )
    # Pending gate: its claim pid is still the creator's.
    write_gate_meta(
        runs / "20260510130002",
        gate_id="pending-gate",
        gate_state="pending",
        gate_creator_claim_pid=tree.creator,
    )
    # Release-policy gate with no claim of its own, recorded decision only.
    write_gate_meta(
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


@pytest.mark.parametrize("stale_reason", ["terminal", "reused_identity"])
def test_markerless_release_gate_is_indexed_and_revalidated(
    tmp_path: Path,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
    stale_reason: str,
) -> None:
    """The production log writer indexes decisions even without RUNNING claims."""
    import os
    import subprocess
    import sys

    from sase.agent.gate_kill_guard import _load_gate_decision_holders
    from tests._agent_process_tree_helpers import wait_for_files

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    artifacts_dir = (
        tmp_path / ".sase" / "projects" / "home" / "artifacts" / "ace-run" / "gate-1"
    )
    artifacts_dir.mkdir(parents=True)
    (artifacts_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": "lane--gate",
                "agent_session": "lane",
                "agent_session_role": "gate",
                "turn_kind": "gate",
                "gate_id": "release-gate",
                "gate_state": "pending",
                "gate_workspace_policy": "release",
            }
        ),
        encoding="utf-8",
    )
    ready = tmp_path / "logged-gate-ready"
    script = """
import os, sys, time
from sase.axe import run_agent_wait_slots
from sase.gate_turn.log import bind_gate_turn_execution_callbacks
run_agent_wait_slots.try_claim_runner_slot_without_parking = (
    lambda *args, claim, **kwargs: claim()
)
callbacks = bind_gate_turn_execution_callbacks(sys.argv[1])
callbacks.on_command_start("gate", "choice", "Fixture", ("true",))
open(sys.argv[2], "w").write(str(os.getpid()))
time.sleep(120)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script, str(artifacts_dir), str(ready)],
        env={**os.environ, "SASE_HOME": str(tmp_path / ".sase")},
        start_new_session=True,
    )
    reap.append(process.pid)
    pid = wait_for_files(tmp_path, ("logged-gate-ready",))["logged-gate-ready"]

    from sase.agent.process_tree import ProcessEnvironCache

    assert ProcessEnvironCache().facts(pid).gate_run_id is None
    assert _load_gate_decision_holders() == {pid: "release-gate"}

    meta_path = artifacts_dir / "agent_meta.json"
    meta = json.loads(meta_path.read_text())
    if stale_reason == "terminal":
        meta["gate_state"] = "answered"
    else:
        meta["gate_decision_identity"] = "reused:0"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    assert pid not in _load_gate_decision_holders()
