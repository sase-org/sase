"""A real gate-kill fixture world for the gate kill guard exit proof.

The world is one project whose agent session ``lane`` has a live creator
turn and a settling gate member, built from real processes and production
helpers:

* The creator carries its launch scratch key, and so do two children of its
  own: one in its process group and one in its own session. A kill of the
  creator must take those two down, which shows the kill really ran its group
  and scratch-key sweep.
* The gate member is staged by :func:`create_gate_turn_member`, then
  answered. The decision run starts with the environment the detached
  ``sase gate answer`` proc gets in production (``_with_operation_paths``,
  then ``_child_environment``). The answer was submitted from the creator's
  environment, so the creator's key is what the gate marker has to scrub.
* The decision run starts its option command (``sleep 120``), with the
  environment ``run_owned_command`` builds, and a parented follow-up launched
  with the agent-launch ownership scrub and its own key.

Every process is a throwaway child of the test; callers pass the ``reap``
list, and its fixture SIGKILLs them all at teardown.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.agent.env_hygiene import (
    scrub_executor_ownership_env,
    scrub_proc_operation_sidecar_env,
)
from sase.core.process_identity import process_identity_token
from sase.env_contracts import SASE_GATE_RUN_ID_ENV, SASE_LAUNCH_SCRATCH_KEY_ENV
from sase.ops.names import GATE_ANSWER
from sase.procs.request import ProcSubmitRequest
from sase.procs.submission import _with_operation_paths
from sase.procs.supervisor import _child_environment
from tests._agent_process_tree_helpers import (
    LAUNCHED_RUNNER_PIDS,
    SLEEPER,
    wait_for_files,
)

PROJECT = "proj"
LANE = "lane"
SIBLING_LANE = "lane-b"
CL_NAME = "feature_x"
GATE_ID = "gate-exit-proof-1"
SIBLING_GATE_ID = "gate-exit-proof-2"
CREATOR_TS = "20261215120000"
SIBLING_CREATOR_TS = "20261215120500"

_CREATOR = f"""
import os, subprocess, sys, time
ready = sys.argv[1]
sleeper = {SLEEPER!r}
def spawn(name, **kwargs):
    subprocess.Popen(
        [sys.executable, "-c", sleeper.format(setup="pass"), os.path.join(ready, name)],
        **kwargs,
    )
spawn("creator_child")
spawn("creator_setsid", start_new_session=True)
open(os.path.join(ready, "creator"), "w").write(str(os.getpid()))
time.sleep(120)
"""

_DECISION = f"""
import json, os, subprocess, sys, time
ready, envs_path = sys.argv[1], sys.argv[2]
with open(envs_path) as f:
    envs = json.load(f)
option = subprocess.Popen(["sleep", "120"], env=envs["option"])
open(os.path.join(ready, "option"), "w").write(str(option.pid))
subprocess.Popen(
    [sys.executable, "-c", {SLEEPER!r}.format(setup="pass"), os.path.join(ready, "followup")],
    env=envs["followup"],
    start_new_session=True,
)
open(os.path.join(ready, "decision"), "w").write(str(os.getpid()))
time.sleep(120)
"""


@dataclass(frozen=True)
class GateKillWorld:
    """Paths and pids of one creator plus its settling gate's decision tree."""

    home: Path
    project_file: Path
    creator_dir: Path
    gate_dir: Path
    pids: dict[str, int]

    @property
    def gate_ts(self) -> str:
        return self.gate_dir.name

    @property
    def creator_side(self) -> dict[str, int]:
        return {
            name: self.pids[name]
            for name in ("creator", "creator_child", "creator_setsid")
        }

    @property
    def gate_side(self) -> dict[str, int]:
        return {name: self.pids[name] for name in ("decision", "option", "followup")}


def read_meta(artifacts_dir: Path) -> dict[str, Any]:
    return json.loads((artifacts_dir / "agent_meta.json").read_text())


def update_meta(artifacts_dir: Path, fields: dict[str, object]) -> None:
    from sase.axe.run_agent_helpers import update_meta_fields

    update_meta_fields(str(artifacts_dir), dict(fields))


def rebuild_artifact_index() -> None:
    """Rebuild the artifact index the real named-agent lookup reads."""
    from sase.core.agent_scan_facade import (
        default_agent_artifact_index_path,
        rebuild_agent_artifact_index,
    )
    from sase.core.paths import sase_projects_dir

    rebuild_agent_artifact_index(
        default_agent_artifact_index_path(), sase_projects_dir()
    )


def gate_claim_pids(world: GateKillWorld) -> list[int]:
    """Return the pids of every RUNNING claim on the settling gate."""
    from sase.running_field import get_claimed_workspaces

    return [
        claim.pid
        for claim in get_claimed_workspaces(str(world.project_file))
        if claim.artifacts_timestamp == world.gate_ts
    ]


def build_world(
    tmp_path: Path,
    creator_key: str,
    reap: list[int],
    monkeypatch: pytest.MonkeyPatch,
) -> GateKillWorld:
    """Build the world under ``tmp_path/home`` and return it."""
    from sase.core.paths import sase_projects_dir
    from sase.gate_turn.start_claim import hold_gate_turn_claim_for_settlement

    home = tmp_path / "home"
    monkeypatch.setenv("SASE_HOME", str(home / ".sase"))
    monkeypatch.delenv(SASE_GATE_RUN_ID_ENV, raising=False)

    project_dir = sase_projects_dir() / PROJECT
    creator_dir = project_dir / "artifacts" / "ace-run" / CREATOR_TS
    creator_pids = _start_creator(tmp_path, creator_key, reap)
    creator = creator_pids["creator"]
    _write_json(
        creator_dir / "agent_meta.json",
        {
            "name": LANE,
            "cl_name": CL_NAME,
            "agent_session": LANE,
            "workflow_name": LANE,
            "model": "test",
            "workspace_num": 1,
            "pid": creator,
            "process_identity": process_identity_token(creator),
            "launch_scratch_key": creator_key,
        },
    )
    gate_dir = stage_gate(LANE, CREATOR_TS, GATE_ID, creator_key, workspace_num=1)
    project_file = project_dir / f"{PROJECT}.sase"
    project_file.write_text(
        "# Test Project\n\nRUNNING:\n  #1 | "
        f"{creator} | ace-gate | {CL_NAME} | {gate_dir.name}"
        f"\n\nNAME: {CL_NAME}\nSTATUS: Ready\n"
    )
    update_meta(
        gate_dir,
        {
            "gate_creator_claim_pid": creator,
            "workspace_num": 1,
        },
    )
    gate_pids = _start_decision_tree(
        tmp_path, _decision_run_env(creator_key, monkeypatch), reap
    )
    decision = gate_pids["decision"]
    option = gate_pids["option"]
    holder = hold_gate_turn_claim_for_settlement(
        str(project_file),
        read_meta(gate_dir),
        artifacts_dir=str(gate_dir),
        update_meta_field=lambda d, k, v: update_meta(Path(d), {k: v}),
        holder_pid=decision,
    )
    update_meta(
        gate_dir,
        {
            "gate_state": "settling",
            "gate_claim_holder_pid": holder or decision,
            "gate_decision_pid": decision,
            "gate_decision_identity": process_identity_token(decision),
            "pid": option,
            "process_identity": process_identity_token(option),
        },
    )
    return GateKillWorld(
        home=home,
        project_file=project_file,
        creator_dir=creator_dir,
        gate_dir=gate_dir,
        pids={**creator_pids, **gate_pids},
    )


def stage_gate(
    lane: str,
    creator_ts: str,
    gate_id: str,
    creator_key: str,
    workspace_num: int,
) -> Path:
    """Stage one pending gate member the way a creator turn does."""
    from sase.gate_turn.member import create_gate_turn_member
    from sase.notification_gates.model_turn import GateTurnSpec

    turn = GateTurnSpec.from_mapping(
        {"pending_status": "GATE", "settled_status": "GATED"},
        branches=(("go",),),
    )
    return Path(
        create_gate_turn_member(
            PROJECT,
            {
                "name": lane,
                "cl_name": CL_NAME,
                "agent_session": lane,
                "model": "test",
                "launch_scratch_key": creator_key,
            },
            lane=lane,
            suffix="--gate",
            prev_artifacts_timestamp=creator_ts,
            workspace_num=workspace_num,
            gate_id=gate_id,
            gate_kind="custom",
            label="Deploy",
            reason="wait for reviewer",
            creator_agent=lane,
            timeout_seconds=86400.0,
            request_fingerprint=None,
            turn=turn,
        )
    )


def stage_pending_sibling_gate(world: GateKillWorld, creator_key: str) -> Path:
    """Stage a second, still-pending gate that has a real gate bundle.

    Its workspace claim carries the live creator pid, as a pending gate's
    claim does, so the guard must not mistake the creator for a decision run.
    """
    from sase.notification_gates.service import create_gate
    from tests._notification_gates_fixtures import gate_spec

    sibling_creator = world.creator_dir.parent / SIBLING_CREATOR_TS
    _write_json(
        sibling_creator / "agent_meta.json",
        {
            "name": SIBLING_LANE,
            "agent_session": SIBLING_LANE,
            "model": "test",
        },
    )
    (sibling_creator / "done.json").write_text("{}")
    bundle = create_gate(gate_spec(request_id=SIBLING_GATE_ID))
    sibling_dir = stage_gate(
        SIBLING_LANE,
        SIBLING_CREATOR_TS,
        SIBLING_GATE_ID,
        creator_key,
        workspace_num=2,
    )
    update_meta(
        sibling_dir,
        {
            "gate_creator_claim_pid": world.pids["creator"],
            "workspace_num": 2,
            "gate_bundle_path": str(bundle.bundle_path),
            "pid": world.pids["creator"],
            "process_identity": process_identity_token(world.pids["creator"]),
        },
    )
    text = world.project_file.read_text()
    claim = (
        f"  #2 | {world.pids['creator']} | ace-gate | {CL_NAME} | {sibling_dir.name}\n"
    )
    world.project_file.write_text(text.replace("\n\nNAME:", "\n" + claim + "\nNAME:"))
    rebuild_artifact_index()
    return sibling_dir


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


def _env_without_ownership() -> dict[str, str]:
    env = dict(os.environ)
    env.pop(SASE_GATE_RUN_ID_ENV, None)
    env.pop(SASE_LAUNCH_SCRATCH_KEY_ENV, None)
    return env


def _start_creator(tmp_path: Path, key: str, reap: list[int]) -> dict[str, int]:
    ready = tmp_path / "creator-ready"
    ready.mkdir()
    proc = subprocess.Popen(
        [sys.executable, "-c", _CREATOR, str(ready)],
        env={**_env_without_ownership(), SASE_LAUNCH_SCRATCH_KEY_ENV: key},
        start_new_session=True,
    )
    reap.append(proc.pid)
    LAUNCHED_RUNNER_PIDS.add(proc.pid)
    pids = wait_for_files(ready, ("creator", "creator_child", "creator_setsid"))
    reap.extend(pids.values())
    return pids


def _decision_run_env(
    creator_key: str, monkeypatch: pytest.MonkeyPatch
) -> dict[str, str]:
    """Build the detached ``sase gate answer`` proc's child environment.

    The answer is submitted from the creator's environment, so the creator's
    launch scratch key is ambient. Production must mark the run and drop the
    key.
    """
    request = ProcSubmitRequest(
        argv=["sase", "gate", "answer", "--id", GATE_ID, "--option", "go"],
        label="gate answer",
        cwd="/tmp",
        origin="test",
        operation=GATE_ANSWER,
    )
    monkeypatch.setenv(SASE_LAUNCH_SCRATCH_KEY_ENV, creator_key)
    overlay = _with_operation_paths(request, proc_id="proc-exit-proof").env
    proc = SimpleNamespace(
        proc_id="proc-exit-proof", log_path="/tmp/proc.log", session_id=""
    )
    env = _child_environment(proc, overlay)
    assert env[SASE_GATE_RUN_ID_ENV] == GATE_ID
    assert SASE_LAUNCH_SCRATCH_KEY_ENV not in env
    return env


def _option_command_env(decision_env: dict[str, str]) -> dict[str, str]:
    """Build the option command env the way ``run_owned_command`` does."""
    from sase.notification_gates.command_runner import (
        GATE_COMMAND_ENV,
        _apply_gate_turn_command_env,
    )

    env = dict(decision_env)
    scrub_proc_operation_sidecar_env(env)
    env[GATE_COMMAND_ENV] = "1"
    _apply_gate_turn_command_env(Path(GATE_ID), env)
    assert env[SASE_GATE_RUN_ID_ENV] == GATE_ID
    return env


def _followup_env(decision_env: dict[str, str]) -> dict[str, str]:
    """Build a follow-up agent launch env: its own key, never gate-owned."""
    env = dict(decision_env)
    scrub_executor_ownership_env(env)
    env[SASE_LAUNCH_SCRATCH_KEY_ENV] = "exit-proof-followup-key"
    assert SASE_GATE_RUN_ID_ENV not in env
    return env


def _start_decision_tree(
    tmp_path: Path, decision_env: dict[str, str], reap: list[int]
) -> dict[str, int]:
    ready = tmp_path / "decision-ready"
    ready.mkdir()
    envs_path = ready / "decision-envs.json"
    _write_json(
        envs_path,
        {
            "option": _option_command_env(decision_env),
            "followup": _followup_env(decision_env),
        },
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", _DECISION, str(ready), str(envs_path)],
        env=decision_env,
        start_new_session=True,
    )
    reap.append(proc.pid)
    pids = wait_for_files(ready, ("decision", "option", "followup"))
    reap.extend(pids.values())
    return pids
