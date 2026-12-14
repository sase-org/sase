"""Host PATH, ambient env, and mixed-wait admission tests for `%proc`.

Split from ``tests.test_launch_proc_runtime``; the original module
re-exports these tests so its import path keeps working.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from sase.agent.launch_admission import dispatch_typed_launch_request
from sase.agent.launch_proc_runtime import dispatch_proc_unit
from sase.agent.launch_types import AgentLaunchResult
from sase.core.agent_launch_wire import (
    AgentUnitWire,
    LaunchPlanWire,
    LaunchUnitWire,
    ProcUnitWire,
    WaitTargetWire,
    agent_launch_wire_to_json_dict,
)
from sase.legacy_xprompt_names import PROMPT_PROC_ORIGIN
from sase.macro.code_value import make_code_value
from sase.procs import wait_for_proc
from tests._launch_admission_helpers import add_agent_record
from tests._launch_proc_runtime_helpers import proc_unit

__all__ = [
    "test_admission_launches_proc_and_mixed_wait_order",
    "test_delayed_proc_after_wait_preserves_the_same_executable_environment",
    "test_standalone_proc_resolves_user_installed_command_and_preserves_host_env",
]


def _plan(*units: LaunchUnitWire, project: str | None = None) -> LaunchPlanWire:
    return LaunchPlanWire(
        schema_version=2,
        launch_kind="multi_prompt",
        selected_project=project,
        content_digest="d" * 64,
        units=list(units),
        approval_preview=["LaunchPlan v2"],
    )


def _run_plan(tmp_path: Path, plan: LaunchPlanWire, **kwargs: Any) -> Any:
    response_dir = tmp_path / "bundle"
    response_dir.mkdir(exist_ok=True)
    result = dispatch_typed_launch_request(
        response_dir,
        {
            "request_id": "req-proc",
            "typed_plan": agent_launch_wire_to_json_dict(plan),
            "dispatch": {"cwd": str(tmp_path), "prompt": "%proc"},
        },
        spawn_coordinator=False,
        **kwargs,
    )
    return result, response_dir


def _write_fake_just(bin_dir: Path, marker: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    fake_just = bin_dir / "just"
    fake_just.write_text(
        "#!/bin/sh\n"
        f'printf "HOST_VAR=%s\\n" "$MARK_HOST_VAR" > {marker}\n'
        f'printf "SASE_AGENT=%s\\n" "${{SASE_AGENT:-}}" >> {marker}\n'
        f'printf "SASE_AGENT_NAME=%s\\n" "${{SASE_AGENT_NAME:-}}" >> {marker}\n'
        f'printf "SASE_CHOP_ID=%s\\n" "${{SASE_CHOP_ID:-}}" >> {marker}\n'
        f'printf "SASE_ARTIFACTS_DIR=%s\\n" "${{SASE_ARTIFACTS_DIR:-}}" >> {marker}\n'
        f'printf "SASE_PROC_SESSION_ID=%s\\n" "${{SASE_PROC_SESSION_ID:-}}" >> {marker}\n',
        encoding="utf-8",
    )
    fake_just.chmod(0o755)


def _set_hostile_ambient_env(monkeypatch: Any, tmp_path: Path) -> None:
    monkeypatch.setenv("MARK_HOST_VAR", "still-here")
    monkeypatch.setenv("SASE_AGENT", "some-agent")
    monkeypatch.setenv("SASE_AGENT_NAME", "some-agent")
    monkeypatch.setenv("SASE_CHOP_ID", "some-chop")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setenv("SASE_PROC_ID", "stale-proc")
    monkeypatch.setenv("SASE_PROC_SESSION_ID", "stale-session")


def _assert_marker_shows_clean_host_environment(marker: Path) -> None:
    lines = dict(
        line.split("=", 1) for line in marker.read_text(encoding="utf-8").splitlines()
    )
    assert lines["HOST_VAR"] == "still-here"
    assert lines["SASE_AGENT"] == ""
    assert lines["SASE_AGENT_NAME"] == ""
    assert lines["SASE_CHOP_ID"] == ""
    assert lines["SASE_ARTIFACTS_DIR"] == ""
    assert lines["SASE_PROC_SESSION_ID"] != "stale-session"


def test_standalone_proc_resolves_user_installed_command_and_preserves_host_env(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """A stand-alone `%proc` must run tools from the caller's PATH.

    Regression test: the prompt-proc branch used to build the child
    environment purely from a hermetic Rust overlay, so `just`, `uv`, and
    Cargo were invisible even though the launching shell had them on PATH.
    """
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    _set_hostile_ambient_env(monkeypatch, tmp_path)
    user_bin = tmp_path / "user-bin"
    marker = tmp_path / "just-ran.txt"
    _write_fake_just(user_bin, marker)
    monkeypatch.setenv("PATH", f"{user_bin}:{os.environ.get('PATH', '')}")

    unit = proc_unit("just", cwd=str(tmp_path), proc_name="checks")
    ok, identity, message, _spawned = dispatch_proc_unit(
        unit,
        "fp-just-immediate",
        {"source_cwd": str(tmp_path), "python_executable": sys.executable},
    )
    assert ok, message
    assert identity is not None
    finished = wait_for_proc(identity, timeout=10)
    assert finished.status == "success", finished.message
    _assert_marker_shows_clean_host_environment(marker)


def test_delayed_proc_after_wait_preserves_the_same_executable_environment(
    monkeypatch: Any, tmp_path: Path
) -> None:
    """A `%proc` admitted only after its wait target resolves must see the
    same executable environment as one admitted immediately."""
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    _set_hostile_ambient_env(monkeypatch, tmp_path)
    user_bin = tmp_path / "user-bin"
    marker = tmp_path / "just-ran.txt"
    _write_fake_just(user_bin, marker)
    monkeypatch.setenv("PATH", f"{user_bin}:{os.environ.get('PATH', '')}")

    agent = LaunchUnitWire(
        logical_id="unit-1",
        source_order=0,
        payload=AgentUnitWire(prompt="review"),
    )
    proc = LaunchUnitWire(
        logical_id="unit-2",
        source_order=1,
        waits=[WaitTargetWire(kind="logical", logical_id="unit-1")],
        payload=ProcUnitWire(
            code=make_code_value("just", "bash", "bash"),
            workspace=False,
            cwd=str(tmp_path),
        ),
    )

    def agent_dispatcher(
        unit: LaunchUnitWire, fingerprint: str
    ) -> tuple[bool, str | None, str | None, list[AgentLaunchResult]]:
        del fingerprint
        add_agent_record("reviewer", outcome="completed")
        return (
            True,
            "reviewer",
            None,
            [
                AgentLaunchResult(
                    pid=9,
                    workspace_num=2,
                    workspace_dir=str(tmp_path / "ws"),
                    output_path=str(tmp_path / "out.log"),
                    agent_name=unit.logical_id,
                )
            ],
        )

    progress, _response_dir = _run_plan(
        tmp_path,
        _plan(agent, proc, project="sase"),
        agent_dispatcher=agent_dispatcher,
    )
    assert progress.summary is not None
    assert progress.summary.launched == 2
    from sase.procs.store import read_procs

    rows = [row for row in read_procs() if row.origin == PROMPT_PROC_ORIGIN]
    assert len(rows) == 1
    finished = wait_for_proc(rows[0].proc_id, timeout=10)
    assert finished.status == "success", finished.message
    _assert_marker_shows_clean_host_environment(marker)


def test_admission_launches_proc_and_mixed_wait_order(
    monkeypatch: Any, tmp_path: Path
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    marker = tmp_path / "mixed.txt"
    agent = LaunchUnitWire(
        logical_id="unit-1",
        source_order=0,
        payload=AgentUnitWire(prompt="review"),
    )
    proc = LaunchUnitWire(
        logical_id="unit-2",
        source_order=1,
        waits=[WaitTargetWire(kind="logical", logical_id="unit-1")],
        payload=ProcUnitWire(
            code=make_code_value(f"printf mixed > {marker}", "bash", "bash"),
            workspace=False,
            cwd=str(tmp_path),
        ),
    )

    def agent_dispatcher(
        unit: LaunchUnitWire, fingerprint: str
    ) -> tuple[bool, str | None, str | None, list[AgentLaunchResult]]:
        del fingerprint
        add_agent_record("reviewer", outcome="completed")
        return (
            True,
            "reviewer",
            None,
            [
                AgentLaunchResult(
                    pid=9,
                    workspace_num=2,
                    workspace_dir=str(tmp_path / "ws"),
                    output_path=str(tmp_path / "out.log"),
                    agent_name=unit.logical_id,
                )
            ],
        )

    progress, response_dir = _run_plan(
        tmp_path,
        _plan(agent, proc, project="sase"),
        agent_dispatcher=agent_dispatcher,
    )
    assert progress.summary is not None
    assert progress.summary.launched == 2
    outcomes = {item.logical_id: item.outcome for item in progress.unit_results}
    assert outcomes == {"unit-1": "launched", "unit-2": "launched"}
    from sase.procs.store import read_procs

    rows = [row for row in read_procs() if row.origin == PROMPT_PROC_ORIGIN]
    assert len(rows) == 1
    finished = wait_for_proc(rows[0].proc_id, timeout=10)
    assert finished.status == "success"
    assert marker.read_text(encoding="utf-8") == "mixed"
    receipt = (response_dir / "launch_admission" / "units" / "unit-2.json").read_text(
        encoding="utf-8"
    )
    assert rows[0].proc_id in receipt
