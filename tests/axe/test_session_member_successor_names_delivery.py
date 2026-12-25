"""Execution-loop delivery clearing and monitor staging tests for session members.

Split from ``tests.axe.test_session_member_successor_names``; the original module
re-exports this test so its import path keeps working.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.axe.run_agent_exec_types import AgentExecContext

__all__ = [
    "test_inprocess_successor_of_suffixed_followup_clears_delivery_and_stages",
]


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
