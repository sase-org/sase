"""``sase agent kill`` on gate members and gate-owned pids.

A pending gate is cancelled, never signalled; a live decision is stopped
through the gate's own decision run; nothing reaches the creator. Every
process here is a throwaway fixture child of the test.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.names._common import NamedAgent
from sase.agent.process_tree import process_is_running
from sase.agent.running import kill_named_agent
from sase.core.process_identity import process_identity_token

from tests._agent_process_tree_helpers import (
    reap as reap,
    scratch_key as scratch_key,
    wait_until_gone,
)
from tests._gate_kill_guard_helpers import launch_gate_tree
from tests._kill_named_agent_dismiss_helpers import (
    _isolated_dismissed_index as _isolated_dismissed_index,
)
from tests._kill_named_agent_dismiss_helpers import patch_home

GATE_ID = "gate-cli-kill-1"
GATE_TS = "20260510130001"


@pytest.fixture(autouse=True)
def _sase_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))


def _gate_member(
    tmp_path: Path, *, claim_pid: int, meta: dict[str, Any]
) -> tuple[Path, Path]:
    project_dir = tmp_path / ".sase" / "projects" / "myproj"
    gate_dir = project_dir / "artifacts" / "ace-run" / GATE_TS
    gate_dir.mkdir(parents=True)
    project_file = project_dir / "myproj.sase"
    project_file.write_text(
        "# Test Project\n\n"
        "RUNNING:\n"
        f"  #1 | {claim_pid} | ace-gate | feature_x | {GATE_TS}\n"
        "\n"
        "NAME: feature_x\n"
        "STATUS: Ready\n"
    )
    (gate_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": "lane--gate",
                "cl_name": "feature_x",
                "agent_session": "lane",
                "agent_session_role": "gate",
                "turn_kind": "gate",
                "workflow_name": "lane",
                "gate_id": GATE_ID,
                "workspace_num": 1,
                **meta,
            }
        )
    )
    return gate_dir, project_file


def _named(gate_dir: Path, name: str = "lane--gate") -> NamedAgent:
    return NamedAgent(
        name=name, artifacts_dir=str(gate_dir), is_done=False, outcome=None
    )


def test_pending_gate_kill_cancels_and_never_signals_the_creator(
    tmp_path: Path, scratch_key: str, reap: list[int]
) -> None:
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=None)
    # While a gate is pending, its ace-gate claim pid is the creator's.
    gate_dir, _ = _gate_member(
        tmp_path,
        claim_pid=tree.creator,
        meta={
            "gate_state": "pending",
            "gate_creator_claim_pid": tree.creator,
            "launch_scratch_key": scratch_key,
        },
    )
    cancelled: list[object] = []

    def fake_cancel(record: object, **_kwargs: object) -> object:
        cancelled.append(record)
        return SimpleNamespace(is_terminal=True, gate_state="stopped")

    with (
        patch_home(tmp_path),
        patch("sase.agent.running.find_named_agent", return_value=_named(gate_dir)),
        patch(
            "sase.gate_turn.store.read_gate_turn_marker",
            return_value=SimpleNamespace(is_terminal=False, gate_state="pending"),
        ),
        patch("sase.gate_turn.cancel.cancel_gate_turn", side_effect=fake_cancel),
        patch("sase.running_field.release_workspace") as release,
    ):
        result = kill_named_agent("lane--gate")

    assert result.success is True, result
    assert result.status == "gate_cancelled"
    assert len(cancelled) == 1
    release.assert_not_called()
    assert process_is_running(tree.creator)
    assert all(process_is_running(pid) for pid in tree.gate_owned.values())


def test_live_decision_kill_stops_the_decision_run_and_spares_the_creator(
    tmp_path: Path, scratch_key: str, reap: list[int]
) -> None:
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=GATE_ID)
    gate_dir, _ = _gate_member(
        tmp_path,
        claim_pid=tree.decision,
        meta={
            "gate_state": "settling",
            "gate_creator_claim_pid": tree.creator,
            "gate_claim_holder_pid": tree.decision,
            "gate_decision_pid": tree.decision,
            "gate_decision_identity": process_identity_token(tree.decision),
            "pid": tree.option,
            "process_identity": process_identity_token(tree.option),
            # A gate meta written before the fix still carries the creator key.
            "launch_scratch_key": scratch_key,
        },
    )

    with (
        patch_home(tmp_path),
        patch("sase.agent.running.find_named_agent", return_value=_named(gate_dir)),
        patch("sase.running_field.release_workspace"),
    ):
        result = kill_named_agent("lane--gate")

    assert result.success is True, result
    assert result.pid == tree.decision
    wait_until_gone(tree.decision, tree.option)
    assert process_is_running(tree.creator)
    assert process_is_running(tree.followup)


def test_kill_of_a_row_whose_pid_is_a_decision_holder_is_a_skip(
    tmp_path: Path,
    scratch_key: str,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree = launch_gate_tree(tmp_path, reap, creator_key=scratch_key, gate_id=None)
    monkeypatch.setattr(
        "sase.agent.gate_kill_guard._load_gate_decision_holders",
        lambda _table=None: {tree.decision: GATE_ID},
    )
    project_dir = tmp_path / ".sase" / "projects" / "myproj"
    agent_dir = project_dir / "artifacts" / "ace-run" / "20260510130000"
    agent_dir.mkdir(parents=True)
    (agent_dir / "agent_meta.json").write_text(json.dumps({"name": "my_agent"}))
    (project_dir / "myproj.sase").write_text(
        "# Test Project\n\nRUNNING:\n"
        f"  #1 | {tree.decision} | run | feature_x | 20260510130000\n\n"
        "NAME: feature_x\nSTATUS: Ready\n"
    )

    with (
        patch_home(tmp_path),
        patch(
            "sase.agent.running.find_named_agent",
            return_value=_named(agent_dir, "my_agent"),
        ),
        patch("sase.running_field.release_workspace") as release,
    ):
        result = kill_named_agent("my_agent")

    assert result.status == "gate_protected"
    assert result.success is False
    release.assert_not_called()
    assert all(process_is_running(pid) for pid in tree.gate_owned.values())


def test_cli_reports_a_gate_protected_kill_as_a_skip(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sase.agent.running import KillResult
    from sase.agents.cli_kill import handle_agents_kill

    skipped = KillResult(
        False,
        "Skipped agent 'my_agent': PID 4242 belongs to a running gate decision",
        reason="gate_protected",
        status="gate_protected",
    )
    with (
        patch("sase.agents.cli_kill.kill_named_agent", return_value=skipped),
        patch("sase.agents.cli_kill.held_record_for_agent", return_value=None),
        pytest.raises(SystemExit) as excinfo,
    ):
        handle_agents_kill(argparse.Namespace(name="my_agent"))

    assert excinfo.value.code == 0
    assert "Skipped agent 'my_agent'" in capsys.readouterr().out
