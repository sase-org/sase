"""Every turn launched for a bead records it, and unrelated launches do not."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent._agent_session_attach_types import AgentSessionAttachLaunchPlan
from sase.agent.detached_child import agent_session_attach_env, spawn_detached_child
from sase.agent.launch_bead import (
    LAUNCH_BEAD_CLOSE_EVENT_FIELD,
    LAUNCH_BEAD_ID_FIELD,
    SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV,
    SASE_LAUNCH_BEAD_ID_ENV,
    assigned_launch_bead_fields,
    launch_bead_env,
    launch_close_events,
    relaunched_launch_bead_env,
)
from sase.agent._launch_spawn_env import _remove_inherited_executor_ownership_env
from sase.axe._run_agent_runner_bootstrap_bead import record_assigned_launch_bead
from sase.axe._run_agent_runner_bootstrap_meta import write_bootstrap_agent_meta
from sase.axe.queue_weight_stamp import SASE_QUEUE_WEIGHT_ROLE_ENV
from sase.axe.run_agent_helpers import create_followup_artifacts
from sase.bead.changes.origin import BeadEventOrigin, bead_event_origin
from sase.bead.model import BeadTier, IssueType, PhaseSize, Resolution
from sase.bead.project import BeadProject
from sase.bead.work import research_task_work_segment_env, task_work_segment_env
from sase.core.agent_scan_facade import (
    query_agent_artifact_index,
    rebuild_agent_artifact_index,
)
from sase.core.agent_scan_wire import AgentArtifactIndexQueryWire
from sase.core.rust import require_rust_binding
from sase.gate_turn.member import create_gate_turn_member
from sase.main.plan_direct_approval_launch import _host_composed_attach_env
from sase.main.plan_direct_approval_types import CoderPlacement
from sase.monitor.member import create_monitor_member
from tests._queue_role_weight_helpers import RELAUNCHED_ROLES

LAUNCH: dict[str, Any] = {
    LAUNCH_BEAD_ID_FIELD: "sase-9",
    LAUNCH_BEAD_CLOSE_EVENT_FIELD: "event-1",
    "follows": ["sase-9"],
}
LAUNCH_ENV = {
    SASE_LAUNCH_BEAD_ID_ENV: "sase-9",
    SASE_LAUNCH_BEAD_CLOSE_EVENT_ENV: "event-1",
    "SASE_LAUNCH_FOLLOWS": "sase-9",
}


def _write_meta(directory: Path, meta: Mapping[str, Any]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return directory


def _read_launch(directory: Path | str) -> dict[str, Any]:
    meta = json.loads((Path(directory) / "agent_meta.json").read_text("utf-8"))
    return {key: meta[key] for key in LAUNCH if key in meta}


def _launch_env(env: Mapping[str, str] | None) -> dict[str, str]:
    return {key: value for key, value in (env or {}).items() if key in LAUNCH_ENV}


@pytest.fixture
def project(tmp_path: Path) -> Any:
    with BeadProject.init(tmp_path / "store") as opened:
        yield opened


def _task(project: BeadProject) -> str:
    return project.create(
        title="Task",
        issue_type=IssueType.TASK,
        size=PhaseSize.SMALL,
        task_type="bug",
        creation_reason="Launch bead test",
    ).id


# --- Launches -------------------------------------------------------------


def test_every_swarm_member_records_the_bead_only_one_is_assigned_to() -> None:
    names = [f"research.sase-9.{role}" for role in ("cld", "cdx", "final", "plan")]
    envs = research_task_work_segment_env(
        "sase-9", names, lead_name=names[-1], close_events={"sase-9": "event-1"}
    )
    owner_env = {
        name: value
        for name, value in LAUNCH_ENV.items()
        if name != "SASE_LAUNCH_FOLLOWS"
    }
    # The owner is told as the owner, so it is the one that does not follow.
    assert [_launch_env(env) for env in envs] == [LAUNCH_ENV] * 3 + [owner_env]
    assert ["SASE_BEAD_ID" in env for env in envs] == [False, False, False, True]


def test_a_launch_on_an_open_bead_records_no_close_event() -> None:
    (env,) = task_work_segment_env("sase-9", close_events={"sase-8": "event-1"})
    assert _launch_env(env) == {SASE_LAUNCH_BEAD_ID_ENV: "sase-9"}


def test_close_events_name_the_close_in_force_and_never_fail_a_launch(
    project: BeadProject, tmp_path: Path
) -> None:
    task = _task(project)
    assert launch_close_events(project.beads_dir, [task], deliberate=False) == {}
    [closed] = project.close([task], reason="No", resolution=Resolution.CANCELED)
    assert launch_close_events(
        project.beads_dir, [task, "store-zz"], deliberate=False
    ) == {task: closed.close_event_id}
    unreadable = tmp_path / "unreadable"
    unreadable.write_text("not a store", encoding="utf-8")
    assert launch_close_events(unreadable, [task], deliberate=True) == {}


def test_the_runner_takes_the_launch_bead_out_of_its_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name, value in LAUNCH_ENV.items():
        monkeypatch.setenv(name, value)
    write_bootstrap_agent_meta(str(tmp_path), output_path="out.log", refreshed=False)
    assert _read_launch(tmp_path) == LAUNCH
    assert _launch_env(os.environ) == {}, "a nested launch must not inherit it"

    # A re-exec keeps what the first pass recorded.
    write_bootstrap_agent_meta(str(tmp_path), output_path="out.log", refreshed=True)
    assert _read_launch(tmp_path) == LAUNCH


def test_a_spawned_agent_drops_an_ambient_launch_bead() -> None:
    env = {**LAUNCH_ENV, "OTHER": "keep"}
    _remove_inherited_executor_ownership_env(env)
    assert env == {"OTHER": "keep"}


def test_a_prompt_that_binds_a_bead_was_launched_for_it(
    project: BeadProject, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = _task(project)
    [closed] = project.close([task], reason="No", resolution=Resolution.CANCELED)
    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_beads_dir_for_project",
        lambda _project: project.beads_dir,
    )
    state = SimpleNamespace(project_name="store", artifacts_dir=str(tmp_path))
    _write_meta(tmp_path, {"pid": 0, "written_since": "keep"})

    def record(bead_id: str | None, meta: dict[str, Any]) -> dict[str, Any]:
        record_assigned_launch_bead(
            state,  # type: ignore[arg-type]
            SimpleNamespace(bead_id=bead_id),  # type: ignore[arg-type]
            meta,
        )
        return {key: meta[key] for key in LAUNCH if key in meta}

    assert record(task, {"pid": 0}) == {
        LAUNCH_BEAD_ID_FIELD: task,
        LAUNCH_BEAD_CLOSE_EVENT_FIELD: closed.close_event_id,
    }
    assert _read_launch(tmp_path)[LAUNCH_BEAD_ID_FIELD] == task
    live = json.loads((tmp_path / "agent_meta.json").read_text("utf-8"))
    assert live["written_since"] == "keep"
    # The launcher's own answer wins, and no bead means nothing to record.
    assert record(task, dict(LAUNCH)) == LAUNCH
    assert record(None, {"pid": 0}) == {}


def test_a_project_without_a_store_still_records_the_bead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_beads_dir_for_project", lambda _project: None
    )
    assert assigned_launch_bead_fields("sase-9", "gone", deliberate=True) == {
        LAUNCH_BEAD_ID_FIELD: "sase-9"
    }


# --- Later turns ------------------------------------------------------------


def test_in_process_follow_ups_monitors_and_gates_keep_the_launch_bead(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    base = {"name": "sase-9--plan", "agent_session": "sase-9", **LAUNCH}
    code = create_followup_artifacts("proj", base, "--code", "20261223120000")
    assert _read_launch(code) == LAUNCH

    shared: dict[str, Any] = {
        "lane": "sase-9",
        "prev_artifacts_timestamp": "20261223120000",
        "workspace_num": None,
        "label": "check",
        "reason": "Verify",
        "request_fingerprint": "f",
    }
    monitor = create_monitor_member(
        "proj",
        base,
        suffix="--mon",
        monitor_id="mon-1",
        command="true",
        cwd=str(tmp_path),
        next_action=None,
        start_status="TESTING",
        stop_status="TESTED",
        timeout_seconds=1.0,
        tail_lines=1,
        next_output="tail",
        **shared,
    )
    assert _read_launch(monitor) == LAUNCH

    turn = SimpleNamespace(
        pending_status="WAITING",
        settled_status="DONE",
        accent=None,
        workspace="keep",
        next=SimpleNamespace(
            fork=False,
            output=(),
            raw_prompt=False,
            prompt=None,
            model=None,
            suffix=None,
            role=None,
        ),
    )
    gate = create_gate_turn_member(
        "proj",
        base,
        suffix="--gate",
        gate_id="gate-1",
        gate_kind="custom",
        creator_agent=None,
        timeout_seconds=None,
        turn=turn,  # type: ignore[arg-type]
        **shared,
    )
    assert _read_launch(gate) == LAUNCH


def _attach_plan(parent: Path, **overrides: Any) -> AgentSessionAttachLaunchPlan:
    return AgentSessionAttachLaunchPlan(
        **{
            "parent_arg": "sess",
            "suffix_arg": "@",
            "parent_name": "sess",
            "parent_base": "sess",
            "parent_timestamp": "20261223120000",
            "parent_artifacts_dir": str(parent),
            "role_suffix": "--1",
            "agent_name": "sess--1",
            "agent_session_role": "root",
            "parent_agent_session_member_name": "sess--0",
            "parent_agent_session_role_suffix": "--0",
            "parent_needs_rename": False,
            "parent_project_name": "proj",
            **overrides,
        }
    )


def test_only_a_host_composed_attach_keeps_the_launch_bead(tmp_path: Path) -> None:
    parent = _write_meta(tmp_path / "parent", {"name": "sess--0"})
    launched = _write_meta(tmp_path / "gate", {"name": "sess--gate", **LAUNCH})
    follow_up = _attach_plan(
        parent, host_composed=True, predecessor_artifacts_dir=str(launched)
    )
    assert _launch_env(agent_session_attach_env(follow_up)) == LAUNCH_ENV
    first = _attach_plan(launched, host_composed=True)
    assert _launch_env(agent_session_attach_env(first)) == LAUNCH_ENV
    # A follow-up must still launch when its predecessor's directory is unknown.
    lost = _attach_plan(parent, host_composed=True, parent_artifacts_dir=None)
    assert _launch_env(agent_session_attach_env(lost)) == {}
    typed_by_a_person = _attach_plan(launched)
    assert _launch_env(agent_session_attach_env(typed_by_a_person)) == {}


def test_a_coder_outside_its_planners_session_keeps_the_launch_bead(
    tmp_path: Path,
) -> None:
    planner = _write_meta(tmp_path / "planner", {"name": "sess--plan", **LAUNCH})
    for directory, expected in [(str(planner), LAUNCH_ENV), (None, {})]:
        env = _host_composed_attach_env(
            "Implement the plan",
            project_name="proj",
            placement=CoderPlacement(
                mode="standalone", planner_artifacts_dir=directory
            ),
        )
        assert env == expected


@pytest.mark.parametrize("continues", [True, False])
def test_a_detached_child_keeps_its_predecessors_launch_bead(
    tmp_path: Path, continues: bool
) -> None:
    predecessor = _write_meta(tmp_path / "failed", {"name": "worker", **LAUNCH})
    spawned: dict[str, Any] = {}
    with patch(
        "sase.agent.hijack.spawn_guard.latch_guard_from_predecessor", return_value=None
    ):
        spawn_detached_child(
            project_name="proj",
            project_file=str(tmp_path / "proj.sase"),
            prompt="Try again",
            workspace_dir=str(tmp_path),
            workspace_num=1,
            cl_name="proj",
            transfer_from_pid=None,
            timestamp="20261223120000",
            spawn_fn=lambda **kwargs: spawned.update(kwargs),  # type: ignore[arg-type,func-returns-value]
            predecessor_artifacts_dir=str(predecessor) if continues else None,
        )
    assert _launch_env(spawned["extra_env"]) == (LAUNCH_ENV if continues else {})


@pytest.mark.parametrize(
    ("origin", "deliberate"),
    [("human", True), ("agent", False), ("host", False), ("bridge", False)],
)
def test_only_a_persons_restart_accepts_a_cancel_that_came_first(
    project: BeadProject,
    monkeypatch: pytest.MonkeyPatch,
    origin: BeadEventOrigin,
    deliberate: bool,
) -> None:
    task = _task(project)
    [closed] = project.close([task], reason="No", resolution=Resolution.CANCELED)
    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_beads_dir_for_project",
        lambda _project: project.beads_dir,
    )
    with bead_event_origin(origin):
        env = relaunched_launch_bead_env({LAUNCH_BEAD_ID_FIELD: task}, "store")
        assert relaunched_launch_bead_env({"bead_id": task}, "store") == {}
    assert env == launch_bead_env(task, closed.close_event_id if deliberate else None)


def _restarted_env(tmp_path: Path, meta: Mapping[str, Any]) -> dict[str, str] | None:
    """Return the environment that a restart of *meta*'s agent launches with."""
    from sase.agent.restart import execute_agent_restart
    from tests._agent_restart_helpers import (
        dummy_plan,
        make_restartable_agent,
        successful_kill,
    )

    artifacts = make_restartable_agent(tmp_path)
    launched: dict[str, Any] = {}

    def launch(_prompt: object, **kwargs: Any) -> list[Any]:
        launched.update(kwargs)
        return []

    with (
        bead_event_origin("host"),
        patch("sase.agent.running.kill_named_agent", return_value=successful_kill()),
        patch("sase.agent.force_reuse_launch.apply_force_reuse_launch"),
        patch("sase.agent.launch_cwd.launch_agents_from_cwd", side_effect=launch),
    ):
        execute_agent_restart(dummy_plan(artifacts, meta=dict(meta)))
    [env] = launched["segment_extra_env"]
    return env


def test_a_restart_passes_the_launch_bead_to_the_new_agent(tmp_path: Path) -> None:
    assert _launch_env(_restarted_env(tmp_path, LAUNCH)) == LAUNCH_ENV


@pytest.mark.parametrize("case", RELAUNCHED_ROLES)
def test_every_new_attempt_keeps_the_weight_role(tmp_path: Path, case: str) -> None:
    from sase.agent.hijack._release_effects import _carry_launch_bead
    from sase.axe.run_agent_retry_spawn import _assignment_retry_env

    meta, role = RELAUNCHED_ROLES[case]
    held = _write_meta(tmp_path / "held", meta)
    reuse_plan = SimpleNamespace(segment_envs=[None])
    _carry_launch_bead(
        {
            "artifacts_dir": str(held),
            "project_file": str(tmp_path / "proj" / "proj.sase"),
        },
        reuse_plan,
    )
    for env in (
        _restarted_env(tmp_path / "restart", meta),
        _assignment_retry_env(str(held), "worker"),
        *reuse_plan.segment_envs,
    ):
        assert (env or {}).get(SASE_QUEUE_WEIGHT_ROLE_ENV) == role


def test_a_hijack_start_over_keeps_the_launch_bead(tmp_path: Path) -> None:
    from sase.agent.hijack._release_effects import _carry_launch_bead

    held = _write_meta(tmp_path / "held", {"name": "worker", **LAUNCH})
    record = {
        "artifacts_dir": str(held),
        "project_file": str(tmp_path / "proj" / "proj.sase"),
    }
    reuse_plan = SimpleNamespace(segment_envs=[None, {"OTHER": "keep"}])
    with bead_event_origin("host"):
        _carry_launch_bead(record, reuse_plan)
        assert reuse_plan.segment_envs == [LAUNCH_ENV, {**LAUNCH_ENV, "OTHER": "keep"}]
        untouched = SimpleNamespace(segment_envs=[None])
        _carry_launch_bead({**record, "artifacts_dir": str(tmp_path)}, untouched)
    assert untouched.segment_envs == [None]


# --- Finding and judging them -----------------------------------------------


def test_the_index_finds_agents_by_launch_bead(tmp_path: Path) -> None:
    projects = tmp_path / "projects"
    runs = projects / "proj" / "artifacts" / "ace-run"
    _write_meta(runs / "20261223120000", {"name": "research.sase-9.cld", **LAUNCH})
    _write_meta(runs / "20261223120100", {"name": "sase-9", "bead_id": "sase-9"})
    index = tmp_path / "index.sqlite"
    rebuild_agent_artifact_index(index, projects)
    found = query_agent_artifact_index(
        index,
        projects,
        AgentArtifactIndexQueryWire(
            candidate_filter={
                "kind": "equals",
                "field": "launch_bead",
                "value": "sase-9",
            }
        ),
    )
    [record] = found.records
    assert record.agent_meta is not None
    assert record.agent_meta.name == "research.sase-9.cld"
    assert record.agent_meta.launch_bead_id == "sase-9"
    assert record.agent_meta.launch_bead_close_event == "event-1"


@pytest.mark.parametrize("keep_agents", [False, True])
def test_canceling_a_task_covers_its_swarm_and_its_epic(
    project: BeadProject, keep_agents: bool
) -> None:
    task = _task(project)
    epic = project.create(
        title="Epic",
        issue_type=IssueType.PLAN,
        tier=BeadTier.EPIC,
        parent_id=task,
        creation_reason="Launch bead test",
    ).id
    swarm = research_task_work_segment_env(task, ["a", "b", "c"], lead_name="c")
    beads = [env[SASE_LAUNCH_BEAD_ID_ENV] for env in swarm] + [epic]
    with bead_event_origin("human"):
        project.close(
            [task],
            reason="Not needed",
            resolution=Resolution.CANCELED,
            force=True,
            keep_agents=keep_agents,
        )
    verdicts = require_rust_binding("bead_cancel_verdicts")(
        {
            "beads": require_rust_binding("bead_cancel_facts")(
                str(project.beads_dir), beads
            ),
            "agents": [
                {"key": str(index), LAUNCH_BEAD_ID_FIELD: bead}
                for index, bead in enumerate(beads)
            ],
        }
    )
    expected = ("leave_alone", "keep_agents") if keep_agents else ("stop", None)
    assert [(item["verdict"], item["reason"]) for item in verdicts] == [expected] * 4
