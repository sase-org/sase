"""Tests for run_agent_exec phase environment handling."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from sase.axe.run_agent_exec import (
    AgentExecContext,
    LoopState,
    _AgentExecResult,
    _finalize_loop,
    _publish_phase_env,
    run_execution_loop,
)
from sase.axe.run_agent_exec_retry import RetryTracker
from sase.macro.models import Macro
from sase.macro.workflow_models import Workflow

from tests._axe_run_agent_exec_helpers import make_exec_ctx


@pytest.mark.parametrize("outcome", ["completed", "epic_approved"])
def test_finalize_loop_handles_killed_iteration_without_result(
    tmp_path: Path,
    outcome: str,
) -> None:
    """A killed plan iteration never crashes finalization when result is None."""
    ctx = make_exec_ctx(tmp_path, is_home_mode=True, project_name="home")
    state = LoopState(
        current_prompt="prompt",
        current_role_suffix="--plan",
        current_artifacts_dir=ctx.artifacts_dir,
        loop_outcome=outcome,
        sdd_spec_path=None,
        original_prompt="prompt",
    )

    with (
        patch(
            "sase.axe.run_agent_exec_finalize.save_chat_history",
            return_value=str(tmp_path / "chat.md"),
        ),
        patch(
            "sase.axe.image_attachments.collect_agent_markdown_paths",
            return_value=[],
        ),
        patch("sase.axe.image_attachments.collect_agent_image_paths", return_value=[]),
    ):
        result = _finalize_loop(ctx, state, RetryTracker(retry_cfg=None), None)

    assert result.success is True
    assert result.outcome == outcome


def test_publish_phase_env_sets_both_vars_to_phase(tmp_path: Path, monkeypatch) -> None:
    """The helper publishes the current phase's artifacts dir + 14-digit timestamp."""
    monkeypatch.delenv("SASE_AGENT_TIMESTAMP", raising=False)
    monkeypatch.delenv("SASE_ARTIFACTS_DIR", raising=False)
    monkeypatch.setenv("SASE_AGENT_ROOT_TIMESTAMP", "20260501090000")

    phase_dir = tmp_path / "20260501123045"
    phase_dir.mkdir()
    _publish_phase_env(str(phase_dir))

    import os as _os

    assert _os.environ["SASE_ARTIFACTS_DIR"] == str(phase_dir)
    assert _os.environ["SASE_AGENT_TIMESTAMP"] == "20260501123045"
    assert _os.environ["SASE_AGENT_ROOT_TIMESTAMP"] == "20260501090000"


def test_run_execution_loop_publishes_phase_timestamp(
    tmp_path: Path, monkeypatch
) -> None:
    """The loop sets SASE_AGENT_TIMESTAMP to the current 14-digit phase timestamp."""
    monkeypatch.setenv("SASE_AGENT_TIMESTAMP", "260408_120000")
    monkeypatch.delenv("SASE_AGENT_ROOT_TIMESTAMP", raising=False)

    artifacts = tmp_path / "20260408120000"
    artifacts.mkdir()
    ctx = AgentExecContext(
        cl_name="test-cl",
        project_file=str(tmp_path / "project.sase"),
        workspace_dir=str(tmp_path),
        output_path=str(tmp_path / "output.log"),
        workspace_num=1,
        timestamp="20260408_120000",
        update_target="",
        project_name="sase",
        is_home_mode=False,
        artifacts_dir=str(artifacts),
        artifacts_timestamp="20260408_120000",
        vcs_tag=None,
        agent_name="agent",
        agent_model=None,
        agent_llm_provider=None,
        agent_vcs_provider=None,
        agent_hidden=False,
        agent_meta={},
        local_macros={},
    )
    anon_workflow = SimpleNamespace(name="anon", macros={})
    final_result = _AgentExecResult(success=True, current_artifacts_dir=str(artifacts))
    observed_timestamp: dict[str, str] = {}
    observed_root_timestamp: dict[str, str] = {}

    def _capture_env(*_args, **_kwargs):
        import os as _os

        observed_timestamp["value"] = _os.environ.get("SASE_AGENT_TIMESTAMP", "")
        observed_root_timestamp["value"] = _os.environ.get(
            "SASE_AGENT_ROOT_TIMESTAMP", ""
        )
        return SimpleNamespace(response_text="")

    with (
        patch("sase.history.chat.generate_chat_filename", return_value="test_chat"),
        patch(
            "sase.history.chat.get_chat_file_path",
            return_value="/tmp/test_chat.md",
        ),
        patch(
            "sase.macro.models.create_anonymous_workflow",
            return_value=anon_workflow,
        ),
        patch(
            "sase.macro.workflow_runner.execute_workflow",
            side_effect=_capture_env,
        ),
        patch("sase.axe.run_agent_exec.was_killed", return_value=False),
        patch("sase.axe.run_agent_exec.reset_killed"),
        patch("sase.axe.run_agent_exec._finalize_loop", return_value=final_result),
    ):
        run_execution_loop(ctx, "prompt")

    assert observed_timestamp["value"] == "20260408120000"
    assert observed_root_timestamp["value"] == "20260408120000"


@pytest.mark.parametrize(
    ("prompt", "declared"),
    [("Sum it all up.", []), ("Later: #_ask", ["_ask", "_style"])],
    ids=["expanded", "still-used"],
)
def test_run_execution_loop_declares_only_the_local_macros_in_use(
    tmp_path: Path, prompt: str, declared: list[str]
) -> None:
    """An expanded macro left behind would fail the validation of the workflow."""
    ctx = make_exec_ctx(tmp_path, is_home_mode=True, project_name="home")
    ctx.local_macros = {
        "_ask": Macro(name="_ask", content="Sum it all up. #_style"),
        "_style": Macro(name="_style", content="Be brief."),
        "_other": Macro(name="_other", content="For somebody else."),
    }
    seen: list[list[str]] = []

    def declare(*_args: object, workflow_obj: Workflow, **_kwargs: object) -> object:
        seen.append(list(workflow_obj.macros))
        return SimpleNamespace(response_text="")

    final_result = _AgentExecResult(success=True, current_artifacts_dir=str(tmp_path))
    with (
        patch("sase.macro.workflow_runner.execute_workflow", side_effect=declare),
        patch("sase.axe.run_agent_exec.was_killed", return_value=False),
        patch("sase.axe.run_agent_exec.reset_killed"),
        patch("sase.axe.run_agent_exec._finalize_loop", return_value=final_result),
    ):
        run_execution_loop(ctx, prompt)

    assert seen == [declared]


def test_finalize_loop_restores_original_agent_timestamp(
    tmp_path: Path, monkeypatch
) -> None:
    """_finalize_loop restores SASE_AGENT_TIMESTAMP to its pre-loop value."""
    monkeypatch.setenv("SASE_AGENT_TIMESTAMP", "260408_120000")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", "/should/be/cleared")
    monkeypatch.setenv("SASE_AGENT_ROOT_TIMESTAMP", "20260408120000")

    ctx = make_exec_ctx(tmp_path, is_home_mode=True, project_name="home")
    state = LoopState(
        current_prompt="prompt",
        current_role_suffix="",
        current_artifacts_dir=ctx.artifacts_dir,
        loop_outcome="completed",
        sdd_spec_path=None,
        original_prompt="prompt",
        original_agent_timestamp="260408_120000",
    )
    chat = tmp_path / "chat.md"

    import os as _os

    _os.environ["SASE_AGENT_TIMESTAMP"] = "20260408120000"
    _os.environ["SASE_AGENT_ROOT_TIMESTAMP"] = "20260408120000"

    with (
        patch(
            "sase.axe.run_agent_exec_finalize.save_chat_history",
            return_value=str(chat),
        ),
        patch(
            "sase.axe.image_attachments.collect_agent_markdown_paths",
            return_value=[],
        ),
        patch("sase.axe.image_attachments.collect_agent_image_paths", return_value=[]),
    ):
        _finalize_loop(
            ctx,
            state,
            RetryTracker(retry_cfg=None),
            SimpleNamespace(response_text="done"),
        )

    assert _os.environ.get("SASE_AGENT_TIMESTAMP") == "260408_120000"
    assert "SASE_ARTIFACTS_DIR" not in _os.environ
    assert "SASE_AGENT_ROOT_TIMESTAMP" not in _os.environ


def test_finalize_loop_clears_agent_timestamp_when_unset_at_entry(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Finalize clears the per-phase value when no timestamp existed at loop entry."""
    monkeypatch.delenv("SASE_AGENT_TIMESTAMP", raising=False)

    ctx = make_exec_ctx(tmp_path, is_home_mode=True, project_name="home")
    state = LoopState(
        current_prompt="prompt",
        current_role_suffix="",
        current_artifacts_dir=ctx.artifacts_dir,
        loop_outcome="completed",
        sdd_spec_path=None,
        original_prompt="prompt",
        original_agent_timestamp=None,
    )
    chat = tmp_path / "chat.md"

    import os as _os

    _os.environ["SASE_AGENT_TIMESTAMP"] = "20260408120000"
    _os.environ["SASE_AGENT_ROOT_TIMESTAMP"] = "20260408120000"

    with (
        patch(
            "sase.axe.run_agent_exec_finalize.save_chat_history",
            return_value=str(chat),
        ),
        patch(
            "sase.axe.image_attachments.collect_agent_markdown_paths",
            return_value=[],
        ),
        patch("sase.axe.image_attachments.collect_agent_image_paths", return_value=[]),
    ):
        _finalize_loop(
            ctx,
            state,
            RetryTracker(retry_cfg=None),
            SimpleNamespace(response_text="done"),
        )

    assert "SASE_AGENT_TIMESTAMP" not in _os.environ
    assert "SASE_AGENT_ROOT_TIMESTAMP" not in _os.environ


_MONITOR_DELIVERY_ENV = (
    "SASE_MONITOR_CONTINUATION",
    "SASE_MONITOR_DELIVERY_ARTIFACTS_DIR",
    "SASE_MONITOR_DELIVERY_KEY",
    "SASE_MONITOR_DELIVERY_IDENTITY",
)


def _snapshot_phase_identity() -> dict[str, str | None]:
    import os as _os

    return {
        "SASE_AGENT_NAME": _os.environ.get("SASE_AGENT_NAME"),
        "SASE_ARTIFACTS_DIR": _os.environ.get("SASE_ARTIFACTS_DIR"),
        **{key: _os.environ.get(key) for key in _MONITOR_DELIVERY_ENV},
    }


def _set_monitor_delivery_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SASE_MONITOR_CONTINUATION", "1")
    monkeypatch.setenv("SASE_MONITOR_DELIVERY_ARTIFACTS_DIR", str(tmp_path / "mon"))
    monkeypatch.setenv("SASE_MONITOR_DELIVERY_KEY", '{"monitor_id":"m1"}')
    monkeypatch.setenv("SASE_MONITOR_DELIVERY_IDENTITY", "agent--1")


def test_publish_phase_env_sets_agent_name_from_agent_meta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_AGENT_NAME", "stale--1")
    phase_dir = tmp_path / "20260501123045"
    phase_dir.mkdir()
    (phase_dir / "agent_meta.json").write_text(
        '{"name": "session--code"}', encoding="utf-8"
    )

    _publish_phase_env(str(phase_dir), agent_name="ignored--fallback")

    import os as _os

    assert _os.environ["SASE_AGENT_NAME"] == "session--code"


def test_publish_phase_env_falls_back_to_agent_name_kwarg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_AGENT_NAME", "stale--1")
    phase_dir = tmp_path / "20260501123045"
    phase_dir.mkdir()
    (phase_dir / "agent_meta.json").write_text("{}", encoding="utf-8")

    _publish_phase_env(str(phase_dir), agent_name="session--code")

    import os as _os

    assert _os.environ["SASE_AGENT_NAME"] == "session--code"


def test_publish_phase_env_leaves_agent_name_when_neither_source_is_present(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_AGENT_NAME", "review-agent")
    phase_dir = tmp_path / "20260501123045"
    phase_dir.mkdir()

    _publish_phase_env(str(phase_dir))

    import os as _os

    assert _os.environ["SASE_AGENT_NAME"] == "review-agent"


def test_run_execution_loop_preserves_delivery_env_on_inprocess_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "20260408120000"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text(
        '{"name": "agent--1", "agent_session": "agent"}', encoding="utf-8"
    )
    ctx = AgentExecContext(
        cl_name="test-cl",
        project_file=str(tmp_path / "project.sase"),
        workspace_dir=str(tmp_path),
        output_path=str(tmp_path / "output.log"),
        workspace_num=1,
        timestamp="20260408_120000",
        update_target="",
        project_name="sase",
        is_home_mode=False,
        artifacts_dir=str(artifacts),
        artifacts_timestamp="20260408_120000",
        vcs_tag=None,
        agent_name="agent--1",
        agent_model=None,
        agent_llm_provider=None,
        agent_vcs_provider=None,
        agent_hidden=False,
        agent_meta={"name": "agent--1", "agent_session": "agent"},
        local_macros={},
    )
    anon_workflow = SimpleNamespace(name="anon", macros={})
    snapshots: list[dict[str, str | None]] = []
    calls = {"n": 0}

    def _execute(*_args, **_kwargs):
        snapshots.append(_snapshot_phase_identity())
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("transient")
        return SimpleNamespace(response_text="")

    monkeypatch.setenv("SASE_AGENT_NAME", "agent--1")
    _set_monitor_delivery_env(monkeypatch, tmp_path)

    with (
        patch("sase.history.chat.generate_chat_filename", return_value="test_chat"),
        patch("sase.history.chat.get_chat_file_path", return_value="/tmp/test_chat.md"),
        patch(
            "sase.macro.models.create_anonymous_workflow",
            return_value=anon_workflow,
        ),
        patch("sase.macro.workflow_runner.execute_workflow", side_effect=_execute),
        patch("sase.axe.run_agent_exec.was_killed", return_value=False),
        patch("sase.axe.run_agent_exec.reset_killed"),
        patch(
            "sase.axe.run_agent_exec.dispatch_completed_staged_handoff",
            return_value=None,
        ),
        patch(
            "sase.axe.run_agent_exec.handle_workflow_error",
            return_value="continue",
        ),
        patch(
            "sase.axe.run_agent_exec._finalize_loop",
            return_value=_AgentExecResult(
                success=True, current_artifacts_dir=str(artifacts)
            ),
        ),
    ):
        run_execution_loop(ctx, "prompt")

    assert len(snapshots) == 2
    for snapshot in snapshots:
        assert snapshot["SASE_AGENT_NAME"] == "agent--1"
        assert snapshot["SASE_ARTIFACTS_DIR"] == str(artifacts)
        assert snapshot["SASE_MONITOR_CONTINUATION"] == "1"
        assert snapshot["SASE_MONITOR_DELIVERY_KEY"] == '{"monitor_id":"m1"}'
        assert snapshot["SASE_MONITOR_DELIVERY_IDENTITY"] == "agent--1"


def test_run_execution_loop_updates_name_and_clears_delivery_env_on_successor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    launch_dir = tmp_path / "20260408120000"
    code_dir = tmp_path / "20260408120100"
    launch_dir.mkdir()
    code_dir.mkdir()
    (launch_dir / "agent_meta.json").write_text(
        '{"name": "agent--1", "agent_session": "agent"}', encoding="utf-8"
    )
    (code_dir / "agent_meta.json").write_text(
        '{"name": "agent--code", "agent_session": "agent"}', encoding="utf-8"
    )
    ctx = AgentExecContext(
        cl_name="test-cl",
        project_file=str(tmp_path / "project.sase"),
        workspace_dir=str(tmp_path),
        output_path=str(tmp_path / "output.log"),
        workspace_num=1,
        timestamp="20260408_120000",
        update_target="",
        project_name="sase",
        is_home_mode=False,
        artifacts_dir=str(launch_dir),
        artifacts_timestamp="20260408_120000",
        vcs_tag=None,
        agent_name="agent--1",
        agent_model=None,
        agent_llm_provider=None,
        agent_vcs_provider=None,
        agent_hidden=False,
        agent_meta={"name": "agent--1", "agent_session": "agent"},
        local_macros={},
    )
    anon_workflow = SimpleNamespace(name="anon", macros={})
    snapshots: list[dict[str, str | None]] = []

    def _execute(*_args, **_kwargs):
        snapshots.append(_snapshot_phase_identity())
        return SimpleNamespace(response_text="")

    def _handoff(_ctx: object, state: object) -> None:
        state.current_prompt = "coder prompt"
        state.current_role_suffix = "--code"
        state.current_artifacts_dir = str(code_dir)
        state.agent_step = 2
        return None

    monkeypatch.setenv("SASE_AGENT_NAME", "agent--1")
    _set_monitor_delivery_env(monkeypatch, tmp_path)

    with (
        patch("sase.history.chat.generate_chat_filename", return_value="test_chat"),
        patch("sase.history.chat.get_chat_file_path", return_value="/tmp/test_chat.md"),
        patch(
            "sase.macro.models.create_anonymous_workflow",
            return_value=anon_workflow,
        ),
        patch("sase.macro.workflow_runner.execute_workflow", side_effect=_execute),
        patch("sase.axe.run_agent_exec.was_killed", side_effect=[True, False]),
        patch("sase.axe.run_agent_exec.reset_killed"),
        patch(
            "sase.axe.run_agent_exec._handle_killed_iteration",
            side_effect=_handoff,
        ),
        patch(
            "sase.axe.run_agent_exec.dispatch_completed_staged_handoff",
            return_value=None,
        ),
        patch(
            "sase.axe.run_agent_exec._finalize_loop",
            return_value=_AgentExecResult(
                success=True, current_artifacts_dir=str(code_dir)
            ),
        ),
    ):
        run_execution_loop(ctx, "prompt")

    assert len(snapshots) == 2
    assert snapshots[0]["SASE_AGENT_NAME"] == "agent--1"
    assert snapshots[0]["SASE_ARTIFACTS_DIR"] == str(launch_dir)
    assert snapshots[0]["SASE_MONITOR_CONTINUATION"] == "1"
    assert snapshots[1]["SASE_AGENT_NAME"] == "agent--code"
    assert snapshots[1]["SASE_ARTIFACTS_DIR"] == str(code_dir)
    for key in _MONITOR_DELIVERY_ENV:
        assert snapshots[1][key] is None


def test_run_execution_loop_starts_change_tracking_before_the_prompt(
    tmp_path: Path, monkeypatch
) -> None:
    """A bead change that lands while the prompt runs must count as unread."""
    monkeypatch.delenv("SASE_AGENT_ROOT_TIMESTAMP", raising=False)
    ctx = make_exec_ctx(tmp_path, is_home_mode=True)
    order: list[object] = []

    with (
        patch(
            "sase.bead.changes.session.start_change_session",
            side_effect=lambda **kwargs: order.append(kwargs),
        ),
        patch(
            "sase.bead.contributions.save_missing_in_background",
            side_effect=lambda run: order.append(("save missing", run)),
        ),
        patch(
            "sase.macro.models.create_anonymous_workflow",
            return_value=SimpleNamespace(name="anon", macros={}),
        ),
        patch(
            "sase.macro.workflow_runner.execute_workflow",
            side_effect=lambda *_args, **_kwargs: order.append("prompt"),
        ),
        patch(
            "sase.axe.run_agent_exec._finalize_loop",
            return_value=_AgentExecResult(
                success=True, current_artifacts_dir=ctx.artifacts_dir
            ),
        ),
    ):
        run_execution_loop(ctx, "do work")

    assert order == [
        ("save missing", ctx.artifacts_dir),
        {"artifacts_dir": ctx.artifacts_dir, "workspace_dir": ctx.workspace_dir},
        "prompt",
    ]
