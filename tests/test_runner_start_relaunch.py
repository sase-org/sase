"""A launched runner can be started again after its temporary files are gone.

Every test launches a real process through the real launcher, removes what the
launch kept in temporary storage, and boots a second process from the start file.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from sase.agent._agent_session_attach_types import AgentSessionAttachDirective
from sase.agent._runner_start_values import SETTLED_LAUNCH_VALUES
from sase.agent.detached_child import spawn_agent_session_successor
from sase.agent.launch_unit import launch_unit_env
from sase.agent.multi_prompt_launcher import launch_multi_prompt_agents
from sase.agent.runner_relaunch import RunnerRelaunchError, prepare_runner_relaunch
from sase.agent.runner_start_read import read_runner_start
from sase.agent.scope_sweep import AGENT_SCOPE_UNIT_ENV
from sase.axe.agent_meta import read_live_agent_meta
from sase.axe.commit_expectation_stamp import (
    SOURCE_WORK_PHASE_BEAD,
    commit_expectation_launch_env,
)
from sase.bead.work_env import _bead_env
from sase.macro.models import Macro
from tests._runner_start_helpers import (
    MODEL,
    PROJECT,
    LaunchRig,
    boot_facts,
    start_file,
    start_record,
)

SECRET = "sk-sentinel-31337"

#: What the second boot may see differently. It is told to go on instead of
#: starting over, by the name that the first boot settled on.
_CHANGED_ENV = {
    "SASE_AGENT_GENERATED_NAME",
    "SASE_AGENT_PLANNED_NAME",
    "SASE_AGENT_RUNNER_START_ID",
    "SASE_RUNNER_CODE_REFRESHED",
}


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> LaunchRig:
    return LaunchRig(tmp_path, monkeypatch)


def _boot_twice(rig: LaunchRig, artifacts_dir: str) -> tuple[dict[str, Any], ...]:
    first = boot_facts(artifacts_dir)
    record = start_record(artifacts_dir)
    rig.lose_temporary_storage()
    read = read_runner_start(artifacts_dir)
    assert read.start is not None, read.reason
    second = rig.boot_again(prepare_runner_relaunch(read.start), artifacts_dir)

    for fact in first.keys() - {"argv", "env", "env_after"}:
        assert second[fact] == first[fact], fact
    # Only the prompt file is new, and it is gone again.
    changed = [
        new
        for old, new in zip(first["argv"], second["argv"], strict=True)
        if old != new
    ]
    assert changed == [second["argv"][7]]
    assert not Path(changed[0]).exists()
    # The file outlives the second boot, so that a third one works as well.
    assert start_record(artifacts_dir) == record
    assert read_runner_start(artifacts_dir).status == "ready"
    return first, second


def _differing(first: dict[str, str], second: dict[str, str]) -> set[str]:
    return {name for name in first | second if first.get(name) != second.get(name)}


def test_an_ordinary_waiter(rig: LaunchRig) -> None:
    rig.monkeypatch.setenv("SENTINEL", SECRET)
    # A parent that owns a scope launches. No scope is made here (the suite
    # turns wrapping off), so neither boot may inherit the parent's marker.
    rig.monkeypatch.setenv(AGENT_SCOPE_UNIT_ENV, "sase-agent-1-2.scope")
    result = rig.launch(
        "%wait:other\nDo the work.",
        extra_env={AGENT_SCOPE_UNIT_ENV: "sase-agent-1-2.scope"},
    )
    assert SECRET not in start_file(result.artifacts_dir).read_text(encoding="utf-8")
    assert stat.S_IMODE(start_file(result.artifacts_dir).stat().st_mode) == 0o600

    # The process that starts it again is a job, which has values of its own.
    for name in ("SASE_JOB_NAME", "SASE_CHOP_NAME", "SASE_BEAD_ID", "SASE_REPEAT_NAME"):
        rig.monkeypatch.setenv(name, "someone-else")
    rig.monkeypatch.setenv(AGENT_SCOPE_UNIT_ENV, "sase-agent-3-4.scope")
    first, second = _boot_twice(rig, result.artifacts_dir)

    for facts in (first, second):
        assert AGENT_SCOPE_UNIT_ENV not in facts["env"]
        assert AGENT_SCOPE_UNIT_ENV not in facts["env_after"]
    assert first["waits"] == ["other"]
    assert second["python"] == sys.executable
    assert second["env"]["SASE_AGENT_PLANNED_NAME"] == first["name"]
    assert _differing(first["env"], second["env"]) <= _CHANGED_ENV
    assert _differing(first["env_after"], second["env_after"]) <= _CHANGED_ENV
    assert Path(second["env"]["TMPDIR"]).is_dir()


def test_a_waiter_without_a_workspace_yet(rig: LaunchRig) -> None:
    result = rig.launch(
        "%wait:other\nDo the work.",
        workspace_num=0,
        deferred_workspace=True,
        vcs_ref=("git", "main"),
        extra_env={"SASE_AGENT_PINNED_WORKSPACE_FALLBACK": "pool"},
    )
    first, second = _boot_twice(rig, result.artifacts_dir)

    assert first["deferred"] is True
    assert second["env"]["SASE_AGENT_VCS_WORKFLOW_TYPE"] == "git"
    assert second["env"]["SASE_GIT_PRE_ALLOCATED"] == "1"
    assert _differing(first["env"], second["env"]) <= _CHANGED_ENV


def test_a_home_agent(rig: LaunchRig) -> None:
    result = rig.launch("%wait:other\nDo the work.", home=True)
    first, _second = _boot_twice(rig, result.artifacts_dir)

    assert f"{os.sep}home{os.sep}" in first["artifacts_dir"]


def test_a_session_member(rig: LaunchRig) -> None:
    parent = rig.launch("%id:worker\nDo the work.")
    result = spawn_agent_session_successor(
        AgentSessionAttachDirective(parent="worker", suffix="code"),
        project_name=PROJECT,
        project_file=rig.project_file(),
        prompt=f"{MODEL}%id(code, session=worker)\n%wait:other\nGo on.",
        workspace_dir=str(rig.workspace),
        workspace_num=12,
        transfer_from_pid=parent.pid,
        predecessor_artifacts_dir=parent.artifacts_dir,
    )
    rig.wait_for_boot(result.artifacts_dir, result.output_path)
    first, second = _boot_twice(rig, result.artifacts_dir)

    assert first["session"] == "worker"
    attach = second["env"]["SASE_AGENT_SESSION_ATTACH"]
    assert attach == first["env"]["SASE_AGENT_SESSION_ATTACH"]


def test_a_swarm_with_local_macros(rig: LaunchRig) -> None:
    results = launch_multi_prompt_agents(
        segments=[
            f"{MODEL}%clan:swarm\n%id:swarm.a\nLook around.",
            f"{MODEL}%id(swarm.b, clan=swarm)\n%wait\n#_ask",
        ],
        local_macros={"_ask": Macro(name="_ask", content="Sum it up.")},
        cl_name="home",
        project_file=rig.project_file("home"),
        project_name="home",
        is_home_mode=True,
        vcs_ref=None,
        multi_agent_prompt_text="the whole swarm",
    )
    for result in results:
        rig.wait_for_boot(result.artifacts_dir, result.output_path)
    first, second = _boot_twice(rig, results[1].artifacts_dir)

    assert first["macros"] == ["_ask"]
    assert first["clan"][0] == "swarm"
    assert first["waits"] == [boot_facts(results[0].artifacts_dir)["name"]]
    for name in ("SASE_AGENT_VAR_UPSTREAMS_JSON", "SASE_MULTI_AGENT_PROMPT_FILE"):
        assert second["env"][name] == first["env"][name]


def test_an_epic_phase(rig: LaunchRig) -> None:
    launch_env = {
        **_bead_env("proj-7.1", epic_id="proj-7", plan_ref="p.md", plan_snapshot="s"),
        **commit_expectation_launch_env(SOURCE_WORK_PHASE_BEAD),
        **launch_unit_env("request", "unit-1", "abc"),
    }
    result = rig.launch("%wait:other\nDo the work.", extra_env=launch_env)
    first, second = _boot_twice(rig, result.artifacts_dir)

    # A value counts as used up only if the boot took it out of the environment,
    # or if nothing but the launcher ever reads it.
    assert SETTLED_LAUNCH_VALUES & first["env_after"].keys() == {
        "SASE_LAUNCH_DISPATCH_FINGERPRINT",
        "SASE_LAUNCH_LOGICAL_ID",
    }
    assert not SETTLED_LAUNCH_VALUES & second["env"].keys() - {
        "SASE_AGENT_PLANNED_NAME"
    }
    assert second["env"]["SASE_BEAD_ID"] == "proj-7.1"
    # What the first boot took is still in the records after the second one.
    meta = read_live_agent_meta(result.artifacts_dir)
    assert meta["launch_bead_id"] == "proj-7.1"
    assert meta["epic_bead_id"] == "proj-7"
    assert meta["launch_unit"] == "request/unit-1/abc"
    assert meta["commit_expectation"]["source"] == SOURCE_WORK_PHASE_BEAD


def test_a_name_that_was_given_away(rig: LaunchRig) -> None:
    result = rig.launch("%wait:other\nDo the work.")
    read = read_runner_start(result.artifacts_dir)
    assert read.start is not None
    rig.monkeypatch.setattr(
        "sase.agent.names.planned_registered_name_belongs_to_artifact",
        lambda *_args: False,
    )
    with pytest.raises(RunnerRelaunchError, match="no longer its name"):
        prepare_runner_relaunch(read.start)
