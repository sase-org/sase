"""Session members compose successor names on their session, not on themselves.

A turn launched as its own process into an existing session (a plan-approval
coder ``<session>--code``, for example) carries its full member name as
``AgentExecContext.agent_name``. Every new turn it creates must still be named
``<session>--<suffix>`` and attach to the session root.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from sase.agent.agent_session_attach import (
    AgentSessionAttachDirective,
    AgentSessionAttachError,
    resolve_agent_session_attach_plan,
)
from sase.axe.run_agent_exec_names import (
    exec_launch_member_suffix,
    exec_session_name,
    exec_turn_name,
)
from sase.axe.run_agent_exec_types import AgentExecContext, LoopState
from tests._dynamic_agent_session_attach_helpers import (
    artifact_record,
    patch_attach_snapshot,
)

_PROJECT = "test_proj"
_ROOT_TS = "20261215090000"
_MEMBER_TS = "20261215091000"


def _ctx(tmp_path: Path, agent_name: str | None, **agent_meta: Any) -> AgentExecContext:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    return AgentExecContext(
        cl_name="test",
        project_file=str(tmp_path / "project.sase"),
        workspace_dir=str(tmp_path),
        output_path=str(tmp_path / "output"),
        workspace_num=1,
        timestamp="20261215T090000",
        update_target="",
        project_name=_PROJECT,
        is_home_mode=False,
        artifacts_dir=str(artifacts),
        artifacts_timestamp="20261215_090000",
        vcs_tag=None,
        agent_name=agent_name,
        agent_model="fakey-large",
        agent_llm_provider="fakey",
        agent_vcs_provider=None,
        agent_hidden=False,
        agent_meta=dict(agent_meta),
        local_macros={},
    )


def _state(artifacts_dir: Path, *, role_suffix: str = "") -> LoopState:
    return LoopState(
        current_prompt="prompt",
        current_role_suffix=role_suffix,
        current_artifacts_dir=str(artifacts_dir),
        loop_outcome="",
        sdd_spec_path=None,
        original_prompt="prompt",
    )


# --- helpers -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("agent_name", "agent_meta", "session", "new_turn", "launch_turn"),
    [
        ("1mk", {}, "1mk", "1mk--plan1", "1mk--plan"),
        ("1mx--code", {"agent_session": "1mx"}, "1mx", "1mx--plan1", "1mx--code"),
        ("fakey-e2e.8", {}, "fakey-e2e.8", "fakey-e2e.8--1", "fakey-e2e.8--plan"),
        (
            "fakey-e2e.8",
            {"agent_session": "fakey-e2e.8"},
            "fakey-e2e.8",
            "fakey-e2e.8--1",
            "fakey-e2e.8--plan",
        ),
        (
            "foo--code",
            {"agent_session": "bar"},
            "foo--code",
            "foo--code--plan1",
            "foo--code--plan",
        ),
    ],
)
def test_exec_names_follow_the_loop_session(
    tmp_path: Path,
    agent_name: str,
    agent_meta: dict[str, Any],
    session: str,
    new_turn: str,
    launch_turn: str,
) -> None:
    from sase.plan_chain import plan_chain_agent_name

    ctx = _ctx(tmp_path, agent_name, **agent_meta)
    suffix = "--1" if "." in agent_name else "--plan1"

    assert exec_session_name(ctx) == session
    assert plan_chain_agent_name(exec_session_name(ctx) or "", suffix) == new_turn
    assert exec_turn_name(ctx, _state(tmp_path)) == launch_turn


def test_exec_turn_name_uses_the_current_role_once_the_loop_moved_on(
    tmp_path: Path,
) -> None:
    ctx = _ctx(tmp_path, "1mx--code", agent_session="1mx")

    assert exec_launch_member_suffix(ctx) == "--code"
    assert exec_turn_name(ctx, _state(tmp_path, role_suffix="--plan1")) == (
        "1mx--plan1"
    )
    assert exec_turn_name(_ctx(tmp_path / "root", "1mk"), _state(tmp_path)) == (
        "1mk--plan"
    )


def test_exec_names_without_an_agent_name_are_none(tmp_path: Path) -> None:
    ctx = _ctx(tmp_path, None, agent_session="1mx")

    assert exec_session_name(ctx) is None
    assert exec_launch_member_suffix(ctx) is None
    assert exec_turn_name(ctx, _state(tmp_path)) is None


# --- staged pipe ---------------------------------------------------------------


def _session_records() -> list[SimpleNamespace]:
    return [
        artifact_record(
            name="acme--plan",
            workflow_name="acme",
            agent_session="acme",
            role_suffix="--plan",
            timestamp=_ROOT_TS,
            project_name=_PROJECT,
        ),
        artifact_record(
            name="acme--code",
            workflow_name="acme",
            agent_session="acme",
            role_suffix="--code",
            parent_timestamp=_ROOT_TS,
            timestamp=_MEMBER_TS,
            project_name=_PROJECT,
            has_done_marker=False,
        ),
    ]


def _patch_resolver_snapshot(
    monkeypatch: pytest.MonkeyPatch, records: list[SimpleNamespace]
) -> None:
    snapshot = SimpleNamespace(records=records)
    monkeypatch.setattr(
        "sase.agent._agent_session_attach_candidates.agent_session_snapshot",
        lambda _project_name: snapshot,
    )
    monkeypatch.setattr(
        "sase.agent._agent_session_attach_candidates.dismissed_identity_dicts",
        lambda: [],
    )
    monkeypatch.setattr("sase.agent.names.get_reserved_agent_names", lambda: set())


def _member_ctx_and_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, taken: tuple[str, ...] = ()
) -> tuple[AgentExecContext, LoopState]:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    extra = [
        artifact_record(name=name, agent_session="acme", project_name=_PROJECT)
        for name in taken
    ]
    _patch_resolver_snapshot(monkeypatch, [*_session_records(), *extra])
    member_meta = {
        "name": "acme--code",
        "workflow_name": "acme",
        "agent_session": "acme",
        "role_suffix": "--code",
        "parent_timestamp": _ROOT_TS,
        "model": "fakey-large",
        "llm_provider": "fakey",
    }
    ctx = _ctx(tmp_path, "acme--code", **member_meta)
    origin = Path(ctx.artifacts_dir)
    (origin / "agent_meta.json").write_text(json.dumps(member_meta), encoding="utf-8")
    return ctx, _state(origin)


def _prepare_pipe(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    name_token: str | None,
    taken: tuple[str, ...] = (),
    saved_suffixes: tuple[str, ...] = (),
) -> dict[str, Any]:
    from sase.axe.run_agent_exec_pipe_staged import prepare_staged_pipe_successor

    ctx, state = _member_ctx_and_state(tmp_path, monkeypatch, taken=taken)
    state.saved_chat_paths = [(suffix, "/tmp/chat.md") for suffix in saved_suffixes]
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_pipe_staged.reserve_launch_timestamp_batch",
        lambda _count: ["20261215101010"],
    )
    monkeypatch.setattr(
        "sase.artifacts.launch_artifacts_dir",
        lambda _project, _timestamp: str(tmp_path / "successor"),
    )
    record = prepare_staged_pipe_successor(
        {
            "prompt": "continue the plan",
            "reason": "hand off",
            "model": None,
            "name_token": name_token,
            "fresh": False,
            "pipe_depth": 0,
        },
        ctx,
        state,
        staged_id="staged-member-pipe",
        provider_response="done",
    )
    return record["successor"]


def test_member_named_pipe_attaches_to_its_session_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    successor = _prepare_pipe(tmp_path, monkeypatch, name_token="plan1")

    assert successor["agent_name"] == "acme--plan1"
    assert successor["role_suffix"] == "--plan1"
    assert successor["workflow_name"] == "acme"
    assert successor["relationships"]["piped_from"] == "acme--code"
    assert successor["attach_plan"]["parent_base"] == "acme"
    assert successor["attach_plan"]["parent_name"] == "acme--plan"
    assert successor["attach_plan"]["agent_name"] == "acme--plan1"


@pytest.mark.parametrize("lost_to", ["another-agent", "this-loop"])
def test_previewed_name_lost_before_adoption_is_numbered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lost_to: str
) -> None:
    from sase.core.paths import sase_projects_dir
    from sase.main.pipe_handler import _preview_named_successor

    ctx, _state_before = _member_ctx_and_state(tmp_path, monkeypatch)
    preview = _preview_named_successor(
        "review",
        meta=ctx.agent_meta,
        artifacts_dir=str(sase_projects_dir() / _PROJECT / "artifacts"),
    )
    assert preview is not None
    assert (preview.name, preview.taken) == ("acme--review", None)

    successor = _prepare_pipe(
        tmp_path,
        monkeypatch,
        name_token="review",
        taken=(preview.name,) if lost_to == "another-agent" else (),
        saved_suffixes=("--review",) if lost_to == "this-loop" else (),
    )

    for saved in (successor, successor["attach_plan"]):
        assert saved["agent_name"] == "acme--review_2"
        assert saved["role_suffix"] == "--review_2"
        assert saved["agent_session_role"] == "review"
    assert successor["loop_state"]["current_role_suffix"] == "--review_2"


def test_member_unnamed_pipe_allocates_the_next_session_number(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    successor = _prepare_pipe(tmp_path, monkeypatch, name_token=None)

    assert re.fullmatch(r"acme--\d+", successor["agent_name"])
    assert successor["attach_plan"]["parent_base"] == "acme"
    assert successor["workflow_name"] == "acme"


# --- staged and in-process successors -----------------------------------------


def test_member_staged_successor_identity_composes_on_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.staged_handoff import write_successor_prompt
    from sase.axe._run_agent_successor_shared import resolved_suffix
    from sase.axe.run_agent_successor_staged_identity import (
        build_staged_successor_identity,
    )
    from sase.axe.run_agent_successor_types import SuccessorRequest

    ctx, state = _member_ctx_and_state(tmp_path, monkeypatch)
    request = SuccessorRequest(
        base_meta=dict(ctx.agent_meta),
        prompt="answered questions",
        suffix_template="--@",
    )
    suffix = resolved_suffix(ctx, request)

    identity = build_staged_successor_identity(
        ctx,
        state,
        request,
        staged_id="staged-member-questions",
        staged_kind="questions",
        suffix=suffix,
        timestamp="20261215101010",
        artifacts_dir=state.current_artifacts_dir,
        convert_timestamp=lambda value: value,
        launch_artifacts_dir=lambda _project, _ts: str(tmp_path / "successor"),
        write_successor_prompt=write_successor_prompt,
    )

    assert re.fullmatch(r"acme--\d+", identity["agent_name"])
    assert not identity["agent_name"].startswith("acme--code--")
    assert identity["workflow_name"] == "acme"
    assert identity["attach_plan"]["parent_base"] == "acme"


def test_member_inprocess_successor_promotes_with_the_session_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.axe.run_agent_successor_inprocess import (
        continue_as_inprocess_successor,
    )
    from sase.axe.run_agent_successor_types import SuccessorRequest

    ctx, state = _member_ctx_and_state(tmp_path, monkeypatch)
    create = Mock(return_value=str(tmp_path / "successor"))
    promote = Mock()

    name = continue_as_inprocess_successor(
        ctx,
        state,
        SuccessorRequest(
            base_meta=dict(ctx.agent_meta),
            prompt="next",
            suffix="--plan1",
        ),
        create_artifacts=create,
        promote=promote,
        store_prompt=Mock(),
        write_model_meta=Mock(),
    )

    assert name == "acme--plan1"
    promote.assert_called_once_with(ctx.artifacts_dir, "acme")
    assert create.call_args.kwargs["agent_name_override"] == "acme--plan1"
    assert create.call_args.kwargs["workflow_name"] == "acme"


def test_promoting_a_member_with_its_session_name_is_a_no_op(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent._agent_session_promotion import promote_agent_to_agent_session

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    artifact_dir = tmp_path / "member"
    artifact_dir.mkdir()
    meta = {
        "name": "1mx--code",
        "workflow_name": "1mx",
        "agent_session": "1mx",
        "role_suffix": "--code",
    }
    meta_path = artifact_dir / "agent_meta.json"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    assert promote_agent_to_agent_session(artifact_dir, "1mx") == "1mx--code"

    persisted = json.loads(meta_path.read_text(encoding="utf-8"))
    assert persisted["name"] == "1mx--code"
    assert persisted["agent_session"] == "1mx"
    assert persisted["role_suffix"] == "--code"


def test_member_final_done_name_composes_on_the_session(tmp_path: Path) -> None:
    from sase.axe.run_agent_exec_finalize_chat import final_done_agent_name

    ctx = _ctx(tmp_path, "1mx--code", agent_session="1mx")
    state = _state(tmp_path, role_suffix="--plan1")
    state.agent_step = 2

    assert final_done_agent_name(ctx, state) == "1mx--plan1"
    state.agent_step = 1
    assert final_done_agent_name(ctx, state) == "1mx--code"


def test_in_process_member_check_composes_on_the_session(tmp_path: Path) -> None:
    from sase.axe.run_agent_exec_staged_adopters import _is_current_in_process_member

    ctx = _ctx(tmp_path, "1mx--code", agent_session="1mx")
    continuation = SimpleNamespace(
        ctx=ctx, state=_state(tmp_path, role_suffix="--plan1")
    )

    assert _is_current_in_process_member(
        continuation,  # type: ignore[arg-type]
        {"name": "1mx--plan1", "agent_session": "1mx"},
    )
    assert not _is_current_in_process_member(
        continuation,  # type: ignore[arg-type]
        {"name": "1mx--code--plan1", "agent_session": "1mx"},
    )


# --- plan gate ------------------------------------------------------------------


def test_member_planner_plan_gate_records_its_real_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.plan_gate_turn.create import _shell_context_inputs

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    meta = {"name": "acme--plan1", "agent_session": "acme", "role_suffix": "--plan1"}
    ctx = _ctx(tmp_path, "acme--plan1", **meta)
    origin = Path(ctx.artifacts_dir)
    (origin / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")

    inputs = _shell_context_inputs(
        str(tmp_path / "plan.md"),
        tier="tale",
        session_id="session",
        ctx=ctx,
        state=_state(origin),
    )

    assert inputs["source_plan_agent_name"] == "acme--plan1"
    assert inputs["source_role_suffix"] == "--plan1"


def test_root_planner_plan_gate_keeps_the_planner_suffix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.plan_chain import PLAN_CHAIN_PLAN_SUFFIX
    from sase.plan_gate_turn.create import _shell_context_inputs

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    ctx = _ctx(tmp_path, "acme")
    origin = Path(ctx.artifacts_dir)
    (origin / "agent_meta.json").write_text(
        json.dumps({"name": "acme"}), encoding="utf-8"
    )

    inputs = _shell_context_inputs(
        str(tmp_path / "plan.md"),
        tier="tale",
        session_id="session",
        ctx=ctx,
        state=_state(origin),
    )

    assert inputs["source_plan_agent_name"] == "acme--plan"
    assert inputs["source_role_suffix"] == PLAN_CHAIN_PLAN_SUFFIX


@pytest.mark.parametrize(
    "agent_meta",
    [{"agent_session": "acme"}, {}],
    ids=["meta-carries-session", "gate-lane-fallback"],
)
def test_plan_gate_followup_rebuilds_the_member_planner_name(
    tmp_path: Path, agent_meta: dict[str, Any]
) -> None:
    from sase.plan_gate_turn.followup import _rebuild_exec_inputs

    artifacts = tmp_path / "gate"
    artifacts.mkdir()
    meta = {
        "gate_kind": "plan",
        "agent_session": "acme",
        "plan_gate_turn_agent_name": "acme--plan1",
        "plan_gate_turn_source_plan_agent_name": "acme--plan1",
        "plan_gate_turn_source_role_suffix": "--plan1",
        "plan_gate_turn_agent_meta": agent_meta,
        "plan_gate_turn_project_name": _PROJECT,
    }

    ctx, state = _rebuild_exec_inputs(str(artifacts), meta)

    assert exec_session_name(ctx) == "acme"
    assert exec_turn_name(ctx, state) == "acme--plan1"


# --- resolver hint (member_hint) --------------------------------------------------


def test_absent_parent_that_is_a_member_names_its_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_attach_snapshot(
        monkeypatch,
        [
            artifact_record(
                name="1mx--plan",
                workflow_name="1mx",
                agent_session="1mx",
                timestamp=_ROOT_TS,
            ),
            artifact_record(
                name="1mx--code",
                workflow_name="1mx",
                agent_session="1mx",
                parent_timestamp=_ROOT_TS,
                timestamp=_MEMBER_TS,
            ),
        ],
    )

    with pytest.raises(AgentSessionAttachError) as exc_info:
        resolve_agent_session_attach_plan(
            AgentSessionAttachDirective(parent="1mx--code", suffix="--plan1"),
            project_name="sase",
        )

    message = str(exc_info.value)
    assert "parent agent '1mx--code' was not found in project 'sase'" in message
    assert "member of agent session '1mx'" in message
    assert "session=1mx " in message


def test_inprocess_successor_of_suffixed_followup_clears_delivery_and_stages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    from types import SimpleNamespace as _NS
    from unittest.mock import patch

    from sase.agent.staged_handoff import STAGED_HANDOFF_FILENAME
    from sase.axe.run_agent_exec import _AgentExecResult, run_execution_loop
    from sase.monitor.continuation_delivery import (
        adopt_ordinary_continuation_delivery,
        claim_ordinary_continuation_dispatch,
        continuation_delivery_env,
    )
    from sase.monitor.start import StartMonitorRequest
    from sase.monitor.start_stage import stage_monitor
    from sase.monitor.store_lane import resolve_caller_agent
    from sase.running_field import WorkspaceClaim
    from tests.monitor._fixtures import (
        make_starter_agent,
        patch_project_records,
        write_project_file,
    )

    session = "sase-1yx.8.1.8.1.land"
    launch_name = f"{session}--1"
    code_name = f"{session}--code"
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    caller_ws = tmp_path / "ws12"
    caller_ws.mkdir()
    write_project_file(
        "proj",
        running_claims=[WorkspaceClaim(12, "ace-run", session, pid=os.getpid())],
    )
    launch_dir = make_starter_agent(
        "proj",
        "20260812120000",
        launch_name,
        agent_session=session,
        model="caller-model",
        workspace_dir=str(caller_ws),
        workspace_num=12,
        pid=os.getpid(),
        cl_name=session,
    )
    code_dir = make_starter_agent(
        "proj",
        "20260812130000",
        code_name,
        agent_session=session,
        model="caller-model",
        workspace_dir=str(caller_ws),
        workspace_num=12,
        pid=os.getpid(),
        cl_name=session,
    )
    Path(launch_dir, STAGED_HANDOFF_FILENAME).write_text(
        json.dumps({"kind": "plan", "staged_id": "predecessor"}),
        encoding="utf-8",
    )
    patch_project_records(monkeypatch, [launch_dir, code_dir])

    monitor_dir = tmp_path / "monitor"
    monitor_dir.mkdir()
    claim = claim_ordinary_continuation_dispatch(
        str(monitor_dir),
        monitor_id="monitor-1",
        result_id="result-1",
        branch="failed",
        selected_action="continue",
        reserved_identity=launch_name,
    )
    assert claim.spawn is True
    delivery_env = continuation_delivery_env(str(monitor_dir), claim.key, launch_name)
    for key, value in delivery_env.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_AGENT_NAME", launch_name)
    adopted = adopt_ordinary_continuation_delivery()
    assert adopted is not None
    assert adopted["disposition"] == "acknowledged"

    ctx = AgentExecContext(
        cl_name=session,
        project_file=str(tmp_path / "project.sase"),
        workspace_dir=str(caller_ws),
        output_path=str(tmp_path / "output"),
        workspace_num=12,
        timestamp="20260812T120000",
        update_target="",
        project_name="proj",
        is_home_mode=False,
        artifacts_dir=launch_dir,
        artifacts_timestamp="20260812_120000",
        vcs_tag=None,
        agent_name=launch_name,
        agent_model="caller-model",
        agent_llm_provider="fakey",
        agent_vcs_provider=None,
        agent_hidden=False,
        agent_meta={"name": launch_name, "agent_session": session},
        local_macros={},
    )
    snapshots: list[dict[str, str | None]] = []
    turn2: dict[str, object] = {}

    def _execute(*_args: object, **_kwargs: object) -> _NS:
        snapshots.append(
            {
                "SASE_AGENT_NAME": os.environ.get("SASE_AGENT_NAME"),
                "SASE_ARTIFACTS_DIR": os.environ.get("SASE_ARTIFACTS_DIR"),
                "SASE_MONITOR_DELIVERY_KEY": os.environ.get(
                    "SASE_MONITOR_DELIVERY_KEY"
                ),
            }
        )
        if len(snapshots) == 2:
            turn2["adopt"] = adopt_ordinary_continuation_delivery()
            caller = resolve_caller_agent(
                "proj",
                os.environ["SASE_AGENT_NAME"],
                artifacts_dir=os.environ.get("SASE_ARTIFACTS_DIR"),
            )
            turn2["caller_dir"] = caller.record.artifact_dir
            staged = stage_monitor(
                StartMonitorRequest(
                    command="true",
                    reason="verify successor pin",
                    timeout_seconds=30.0,
                    cwd=str(caller_ws),
                    project_name="proj",
                    start_status="MONITORING",
                    stop_status="MONITORED",
                )
            )
            turn2["lane"] = staged.record.lane
            turn2["starter"] = staged.record.starter_agent
            turn2["staged_in_code"] = Path(code_dir, STAGED_HANDOFF_FILENAME).is_file()
        return _NS(response_text="")

    def _handoff(_ctx: object, state: object) -> None:
        state.current_prompt = "coder prompt"
        state.current_role_suffix = "--code"
        state.current_artifacts_dir = code_dir
        state.agent_step = 2
        return None

    with (
        patch("sase.history.chat.generate_chat_filename", return_value="test_chat"),
        patch("sase.history.chat.get_chat_file_path", return_value="/tmp/test_chat.md"),
        patch(
            "sase.macro.models.create_anonymous_workflow",
            return_value=_NS(name="anon", macros={}),
        ),
        patch("sase.macro.workflow_runner.execute_workflow", side_effect=_execute),
        patch("sase.axe.run_agent_exec.was_killed", side_effect=[True, False]),
        patch("sase.axe.run_agent_exec.reset_killed"),
        patch("sase.axe.run_agent_exec._handle_killed_iteration", side_effect=_handoff),
        patch(
            "sase.axe.run_agent_exec.dispatch_completed_staged_handoff",
            return_value=None,
        ),
        patch(
            "sase.axe.run_agent_exec._finalize_loop",
            return_value=_AgentExecResult(success=True, current_artifacts_dir=code_dir),
        ),
    ):
        run_execution_loop(ctx, "prompt")

    assert snapshots[0]["SASE_AGENT_NAME"] == launch_name
    assert snapshots[0]["SASE_ARTIFACTS_DIR"] == launch_dir
    assert snapshots[0]["SASE_MONITOR_DELIVERY_KEY"] is not None
    assert snapshots[1]["SASE_AGENT_NAME"] == code_name
    assert snapshots[1]["SASE_ARTIFACTS_DIR"] == code_dir
    assert snapshots[1]["SASE_MONITOR_DELIVERY_KEY"] is None
    assert turn2["adopt"] is None
    assert turn2["caller_dir"] == code_dir
    assert turn2["lane"] == session
    assert turn2["starter"] == code_name
    assert turn2["staged_in_code"] is True
    assert Path(launch_dir, STAGED_HANDOFF_FILENAME).is_file()


def test_absent_parent_without_a_member_record_keeps_the_plain_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_attach_snapshot(monkeypatch, [])

    with pytest.raises(AgentSessionAttachError) as exc_info:
        resolve_agent_session_attach_plan(
            AgentSessionAttachDirective(parent="missing", suffix="--plan1"),
            project_name="sase",
        )

    assert "member of agent session" not in str(exc_info.value)
