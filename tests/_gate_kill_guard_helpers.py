"""Real fixture process trees for the gate kill guard tests.

A "creator" stands in for the agent that staged a gate. A separate "decision
run" (its own session, like a detached ``sase gate answer`` proc) runs an
"option command" child and a parented "follow-up" child that is its own agent
launch (own session and launch scratch key, gate marker stripped). Every
process writes its pid to a ready file and sleeps; tests reap them all.

The gate row metadata and liveness helpers those tests share live here too.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from sase.agent.process_tree import process_is_running
from sase.core.process_identity import process_identity_token
from sase.env_contracts import SASE_GATE_RUN_ID_ENV, SASE_LAUNCH_SCRATCH_KEY_ENV

from tests._agent_process_tree_helpers import SLEEPER, wait_for_files

GATE_ID = "gate-kill-guard-1"

DECISION = f"""
import os, subprocess, sys, time
ready, followup_key = sys.argv[1], sys.argv[2]
sleeper = {SLEEPER!r}
def spawn(name, env=None, **kwargs):
    subprocess.Popen(
        [sys.executable, "-c", sleeper.format(setup="pass"), os.path.join(ready, name)],
        env=env,
        **kwargs,
    )
spawn("option")
followup_env = dict(os.environ)
followup_env.pop({SASE_GATE_RUN_ID_ENV!r}, None)
followup_env[{SASE_LAUNCH_SCRATCH_KEY_ENV!r}] = followup_key
spawn("followup", env=followup_env, start_new_session=True)
open(os.path.join(ready, "decision"), "w").write(str(os.getpid()))
time.sleep(120)
"""

# A creator whose own group also holds a gate-owned child: the shape of a
# decision that runs inline under the creator's process group.
CREATOR_WITH_MARKED_CHILD = f"""
import os, subprocess, sys, time
ready, gate_id = sys.argv[1], sys.argv[2]
sleeper = {SLEEPER!r}
env = dict(os.environ)
env[{SASE_GATE_RUN_ID_ENV!r}] = gate_id
subprocess.Popen(
    [sys.executable, "-c", sleeper.format(setup="pass"), os.path.join(ready, "marked")],
    env=env,
)
open(os.path.join(ready, "creator"), "w").write(str(os.getpid()))
time.sleep(120)
"""


@dataclass(frozen=True)
class GateTree:
    """Pids of one creator plus one gate decision tree."""

    creator: int
    decision: int
    option: int
    followup: int

    @property
    def gate_owned(self) -> dict[str, int]:
        return {
            "decision": self.decision,
            "option": self.option,
            "followup": self.followup,
        }


def _env(**overrides: str | None) -> dict[str, str]:
    env = dict(os.environ)
    env.pop(SASE_GATE_RUN_ID_ENV, None)
    env.pop(SASE_LAUNCH_SCRATCH_KEY_ENV, None)
    for key, value in overrides.items():
        if value is not None:
            env[key] = value
    return env


def start_sleeper(ready: Path, name: str, reap: list[int], **env: str | None) -> int:
    """Start one session-leading sleeper and return its pid."""
    proc = subprocess.Popen(
        [sys.executable, "-c", SLEEPER.format(setup="pass"), str(ready / name)],
        env=_env(**env),
        start_new_session=True,
    )
    reap.append(proc.pid)
    return wait_for_files(ready, (name,))[name]


def launch_gate_tree(
    tmp_path: Path,
    reap: list[int],
    *,
    creator_key: str,
    gate_id: str | None,
    followup_key: str = "followup-key",
) -> GateTree:
    """Start a creator and a decision run that also carries *creator_key*.

    *gate_id* sets the gate-run marker on the decision run; ``None`` models a
    legacy decision run that only a recorded decision identity can protect.
    """
    ready = tmp_path / "gate-tree"
    ready.mkdir()
    creator = start_sleeper(
        ready, "creator", reap, **{SASE_LAUNCH_SCRATCH_KEY_ENV: creator_key}
    )
    decision_proc = subprocess.Popen(
        [sys.executable, "-c", DECISION, str(ready), followup_key],
        env=_env(
            **{
                SASE_LAUNCH_SCRATCH_KEY_ENV: creator_key,
                SASE_GATE_RUN_ID_ENV: gate_id,
            }
        ),
        start_new_session=True,
    )
    reap.append(decision_proc.pid)
    pids = wait_for_files(ready, ("decision", "option", "followup"))
    reap.extend(pids.values())
    return GateTree(
        creator=creator,
        decision=pids["decision"],
        option=pids["option"],
        followup=pids["followup"],
    )


def launch_creator_with_marked_child(
    tmp_path: Path, reap: list[int], *, creator_key: str, gate_id: str
) -> dict[str, int]:
    ready = tmp_path / "creator-group"
    ready.mkdir()
    proc = subprocess.Popen(
        [sys.executable, "-c", CREATOR_WITH_MARKED_CHILD, str(ready), gate_id],
        env=_env(**{SASE_LAUNCH_SCRATCH_KEY_ENV: creator_key}),
        start_new_session=True,
    )
    reap.append(proc.pid)
    pids = wait_for_files(ready, ("creator", "marked"))
    reap.extend(pids.values())
    return pids


def alive(pids: dict[str, int]) -> dict[str, bool]:
    return {name: process_is_running(pid) for name, pid in pids.items()}


def no_holders(_table: object = None) -> dict[int, str]:
    return {}


def write_gate_meta(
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
