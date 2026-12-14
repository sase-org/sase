"""Native stand-alone `%proc` dispatch and supervisor preparation."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.launch_admission import dispatch_typed_launch_request
from sase.agent.launch_hold import LaunchHoldError
from sase.agent.launch_proc_runtime import dispatch_proc_unit
from sase.agent.launch_types import AgentLaunchResult
from sase.core.agent_hold_facade import (
    arm_agent_hold,
    list_agent_holds_without_liveness,
)
from sase.core.agent_launch_facade import (
    parse_proc_duration_seconds,
    proc_dispatch_wire_schema_version,
    resolve_proc_execution_cwd,
    sanitized_proc_env,
    validate_proc_workspace_intent,
    validate_standalone_named_proc_name,
    prompt_proc_origin,
)
from sase.core.agent_launch_wire import (
    AgentUnitWire,
    HoldFieldsWire,
    LaunchPlanWire,
    LaunchUnitWire,
    ProcUnitWire,
    WaitTargetWire,
    agent_launch_wire_to_json_dict,
)
from sase.procs import wait_for_proc
from sase.legacy_xprompt_names import PROMPT_PROC_ORIGIN
from sase.procs.models import (
    DETACHED_PROC_KIND,
    PROC_LIFECYCLE_NAMED_PROC,
    Proc,
)
from sase.procs.runtime import proc_runtime_dir
from sase.macro.code_value import make_code_value
from tests._launch_admission_helpers import add_agent_record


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


def _proc_unit(
    source: str,
    *,
    language: str = "bash",
    workspace: bool = False,
    cwd: str | None = None,
    proc_name: str | None = None,
    label: str | None = None,
    timeout: str | None = None,
    logical_id: str = "unit-1",
    selected_project: str | None = None,
    hold: HoldFieldsWire | None = None,
) -> LaunchUnitWire:
    return LaunchUnitWire(
        logical_id=logical_id,
        source_order=0,
        payload=ProcUnitWire(
            code=make_code_value(source, language, language),
            workspace=workspace,
            cwd=cwd,
            proc_name=proc_name,
            label=label,
            timeout=timeout,
            selected_project=selected_project,
            hold=hold,
        ),
    )


def _launch_hold_armer(
    *,
    key: str = "launch:req-proc-hold/unit-1",
    project: str = "sase",
    done_marker_path: str = "/tmp/launch-receipt.json",
) -> dict[str, object]:
    return {
        "kind": "launch",
        "key": key,
        "display": "proc launch",
        "project": project,
        "agent_name": None,
        "agent_session": None,
        "clan": None,
        "pid": os.getpid(),
        "done_marker_path": done_marker_path,
    }


def _proc_row(
    *,
    proc_id: str,
    status: str = "running",
    proc_name: str = "checks",
    project: str | None = "sase",
    prompt_proc: dict[str, Any] | None = None,
) -> Proc:
    return Proc(
        proc_id=proc_id,
        label=proc_name,
        kind=DETACHED_PROC_KIND,
        status=status,
        command=["bash", "script.sh"],
        cwd="/tmp",
        origin=PROMPT_PROC_ORIGIN,
        created_at="2026-09-17T00:00:00+00:00",
        log_path="/tmp/proc.log",
        lifecycle=PROC_LIFECYCLE_NAMED_PROC,
        project=project,
        proc_name=proc_name,
        prompt_proc=prompt_proc or {"code_digest": "digest"},
    )


def test_rust_helpers_cover_workspace_cwd_and_env_contracts(tmp_path: Path) -> None:
    pytest.importorskip("sase_core_rs")
    nested = tmp_path / "src"
    nested.mkdir()
    assert resolve_proc_execution_cwd(
        True, declared_cwd="src", lease_root=str(tmp_path)
    ) == str(nested.resolve())
    with pytest.raises(ValueError, match="escapes"):
        resolve_proc_execution_cwd(True, declared_cwd="..", lease_root=str(tmp_path))
    outside = tmp_path / "outside"
    outside.mkdir()
    lease = tmp_path / "lease"
    lease.mkdir()
    os.symlink(outside, lease / "escape")
    with pytest.raises(ValueError, match="escapes"):
        resolve_proc_execution_cwd(True, declared_cwd="escape", lease_root=str(lease))
    with pytest.raises(ValueError, match="selected project"):
        validate_proc_workspace_intent(True, None, str(tmp_path))
    with pytest.raises(ValueError, match="ordinary cwd"):
        validate_proc_workspace_intent(False, "sase", None)
    validate_standalone_named_proc_name("checks")
    with pytest.raises(ValueError, match="`--`"):
        validate_standalone_named_proc_name("agent--checks")
    assert parse_proc_duration_seconds("20m") == 1200
    env = sanitized_proc_env(
        {"PATH": "/home/user/.cargo/bin:/usr/bin:/bin"},
        "proc-one",
        str(tmp_path),
        sys.executable,
        selected_project="sase",
        project_file="/tmp/sase.sase",
        workspace_num=12,
    )
    assert env["SASE_PROC_ID"] == "proc-one"
    assert env["SASE_PROJECT"] == "sase"
    assert "SASE_AGENT" not in env
    assert "HOME" not in env
    assert env["PATH"].endswith("/home/user/.cargo/bin:/usr/bin:/bin")
    assert prompt_proc_origin() == PROMPT_PROC_ORIGIN


def test_bash_proc_runs_without_agent_artifacts(
    monkeypatch: Any, tmp_path: Path
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SASE_AGENT", raising=False)
    monkeypatch.delenv("SASE_AGENT_NAME", raising=False)
    marker = tmp_path / "ran.txt"
    unit = _proc_unit(
        f"printf ready > {marker}\nprintf env=$SASE_AGENT.\\n",
        cwd=str(tmp_path),
        proc_name="checks",
    )
    ok, identity, message, spawned = dispatch_proc_unit(
        unit,
        "fp-bash",
        {"source_cwd": str(tmp_path), "python_executable": sys.executable},
    )
    assert ok, message
    assert spawned == []
    assert identity is not None
    finished = wait_for_proc(identity, timeout=10)
    assert finished.status == "success"
    assert finished.origin == PROMPT_PROC_ORIGIN
    assert finished.lifecycle == "named-proc"
    assert finished.proc_name == "checks"
    assert finished.prompt_proc is not None
    assert finished.prompt_proc["code_language"] == "bash"
    assert marker.read_text(encoding="utf-8") == "ready"
    assert not (proc_runtime_dir(finished.proc_id) / "script.sh").exists()
    artifacts = tmp_path / "home" / "projects"
    assert not any(artifacts.rglob("done.json")) if artifacts.exists() else True


def test_proc_dispatch_rebinds_launch_hold_and_settlement_releases_it(
    monkeypatch: Any, tmp_path: Path
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    key = "launch:req-proc-hold/unit-1"
    arm_agent_hold(
        armer=_launch_hold_armer(
            key=key,
            done_marker_path=str(
                tmp_path / "bundle" / "launch_admission" / "receipt.json"
            ),
        ),
        future=True,
        scope="project",
        ttl_seconds=60.0,
    )
    unit = _proc_unit(
        "sleep 1",
        cwd=str(tmp_path),
        proc_name="held-proc",
        hold=HoldFieldsWire(future=True),
    )

    ok, identity, message, spawned = dispatch_proc_unit(
        unit,
        "fp-proc-hold",
        {
            "request_id": "req-proc-hold",
            "selected_project": "sase",
            "source_cwd": str(tmp_path),
            "python_executable": sys.executable,
        },
    )

    assert ok, message
    assert spawned == []
    assert identity is not None
    holds = list_agent_holds_without_liveness()
    assert [hold["armer"]["key"] for hold in holds] == [f"proc:{identity}"]
    assert holds[0]["armer"]["kind"] == "proc"
    assert holds[0]["armer"]["project"] == "sase"
    finished = wait_for_proc(identity, timeout=10)
    assert finished.status == "success", finished.message
    assert list_agent_holds_without_liveness() == []


@pytest.mark.parametrize(
    ("unit_project", "expected"),
    [
        (None, "sase"),
        ("bob-cli", "bob-cli"),
        ("bobs-org/bob-cli", "gh_bobs-org__bob-cli"),
        ("unknown/repo", "unknown/repo"),
    ],
    ids=["plan-project", "own-project", "owner-repo", "unknown-repo"],
)
def test_proc_is_submitted_for_its_own_project(
    unit_project: str | None,
    expected: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A plan can hold procs for several projects."""
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    submitted: list[str | None] = []

    def fake_submit(request: Any, **_kwargs: Any) -> Proc:
        submitted.append(request.project)
        return _proc_row(proc_id="proc-own-project")

    monkeypatch.setattr(
        "sase.agent.launch_proc_runtime.submit_proc_request", fake_submit
    )
    monkeypatch.setattr(
        "sase.agent.launch_cwd_common.resolve_known_project_vcs_launch_ref",
        lambda ref: (
            SimpleNamespace(ref="gh_bobs-org__bob-cli")
            if ref == "#gh:bobs-org/bob-cli"
            else None
        ),
    )

    dispatch_proc_unit(
        _proc_unit("true", workspace=True, selected_project=unit_project),
        "fp-own-project",
        {"selected_project": "sase", "source_cwd": str(tmp_path)},
    )

    assert submitted == [expected]


def test_proc_dispatch_releases_launch_hold_when_rebind_fails(
    tmp_path: Path,
) -> None:
    unit = _proc_unit(
        "echo held",
        cwd=str(tmp_path),
        proc_name="held-proc",
        hold=HoldFieldsWire(future=True),
    )
    proc = _proc_row(proc_id="proc-rebind-fails")
    released: list[tuple[str, str, str | None]] = []

    with (
        patch("sase.agent.launch_proc_runtime._submit_unit", return_value=proc),
        patch("sase.agent.launch_proc_runtime.get_proc", return_value=proc),
        patch(
            "sase.agent.launch_hold.rebind_hold",
            side_effect=LaunchHoldError("%hold: boom"),
        ),
        patch(
            "sase.agent.launch_hold.release_hold_best_effort",
            side_effect=lambda key, *, reason, display=None: (
                released.append((key, reason, display)) or True
            ),
        ),
    ):
        ok, identity, message, spawned = dispatch_proc_unit(
            unit,
            "fp-proc-rebind-fails",
            {"request_id": "req-proc-rebind-fails", "selected_project": "sase"},
        )

    assert ok is True
    assert identity == "proc-rebind-fails"
    assert message is None
    assert spawned == []
    assert released == [
        (
            "launch:req-proc-rebind-fails/unit-1",
            "launch proc hold rebind failed",
            "unit-1",
        )
    ]


def test_proc_dispatch_releases_rebound_hold_when_proc_is_already_terminal(
    tmp_path: Path,
) -> None:
    unit = _proc_unit(
        "echo held",
        cwd=str(tmp_path),
        proc_name="held-proc",
        hold=HoldFieldsWire(future=True),
    )
    proc = _proc_row(proc_id="proc-terminal", status="success")
    released: list[tuple[str, str, str | None]] = []

    with (
        patch("sase.agent.launch_proc_runtime._submit_unit", return_value=proc),
        patch("sase.agent.launch_proc_runtime.get_proc", return_value=proc),
        patch("sase.agent.launch_hold.rebind_hold", return_value={"armer": {}}),
        patch(
            "sase.agent.launch_hold.release_hold_best_effort",
            side_effect=lambda key, *, reason, display=None: (
                released.append((key, reason, display)) or True
            ),
        ),
    ):
        ok, identity, message, spawned = dispatch_proc_unit(
            unit,
            "fp-proc-terminal",
            {"request_id": "req-proc-terminal", "selected_project": "sase"},
        )

    assert ok is True
    assert identity == "proc-terminal"
    assert message is None
    assert spawned == []
    assert released == [
        (
            "proc:proc-terminal",
            "proc completed before launch hold settlement",
            "proc-terminal",
        )
    ]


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

    unit = _proc_unit("just", cwd=str(tmp_path), proc_name="checks")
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


def test_proc_metadata_preserves_label_provenance_through_prepare(
    monkeypatch: Any, tmp_path: Path
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    unit = _proc_unit(
        "printf ready\n",
        cwd=str(tmp_path),
        proc_name="checks",
        label="Verify docs",
    )

    ok, identity, message, _spawned = dispatch_proc_unit(
        unit,
        "fp-label",
        {"source_cwd": str(tmp_path), "python_executable": sys.executable},
    )

    assert ok, message
    assert identity is not None
    from sase.procs.store import get_proc

    submitted = get_proc(identity)
    assert submitted is not None
    assert submitted.prompt_proc is not None
    assert submitted.prompt_proc["label"] == "Verify docs"
    assert submitted.prompt_proc["proc_name"] == "checks"

    finished = wait_for_proc(identity, timeout=10)
    assert finished.status == "success"
    assert finished.prompt_proc is not None
    assert finished.prompt_proc["label"] == "Verify docs"
    assert finished.prompt_proc["proc_name"] == "checks"
    assert finished.prompt_proc["code_digest"]


def test_python_proc_uses_sase_interpreter(monkeypatch: Any, tmp_path: Path) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    marker = tmp_path / "py.txt"
    source = (
        "import pathlib, sys\n"
        f"pathlib.Path({str(marker)!r}).write_text(sys.executable)\n"
    )
    unit = _proc_unit(source, language="python", cwd=str(tmp_path))
    ok, identity, message, _spawned = dispatch_proc_unit(
        unit,
        "fp-python",
        {"source_cwd": str(tmp_path), "python_executable": sys.executable},
    )
    assert ok, message
    assert identity is not None
    finished = wait_for_proc(identity, timeout=10)
    assert finished.status == "success"
    assert marker.read_text(encoding="utf-8") == sys.executable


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


def test_duplicate_fingerprint_does_not_spawn_a_second_child(
    monkeypatch: Any, tmp_path: Path
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    unit = _proc_unit("sleep 2", cwd=str(tmp_path), proc_name="once")
    context = {"source_cwd": str(tmp_path), "python_executable": sys.executable}
    ok1, first, message1, _spawned = dispatch_proc_unit(unit, "fp-once", context)
    assert ok1, message1
    ok2, second, message2, _spawned = dispatch_proc_unit(unit, "fp-once", context)
    assert ok2, message2
    assert first == second
    assert first is not None
    wait_for_proc(first, timeout=10)


def test_timeout_settles_without_agent_slots(monkeypatch: Any, tmp_path: Path) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    unit = _proc_unit("sleep 8", cwd=str(tmp_path), timeout="1s")
    ok, identity, message, spawned = dispatch_proc_unit(
        unit,
        "fp-timeout",
        {"source_cwd": str(tmp_path), "python_executable": sys.executable},
    )
    assert ok, message
    assert spawned == []
    assert identity is not None
    finished = wait_for_proc(identity, timeout=10)
    assert finished.status == "error"
    assert finished.origin == PROMPT_PROC_ORIGIN


def test_prepared_script_mode_is_private(tmp_path: Path) -> None:
    pytest.importorskip("sase_core_rs")
    from sase.core.agent_launch_facade import prepare_proc_script
    from sase.macro.code_value import make_code_value

    work = tmp_path / "work"
    work.mkdir()
    code = make_code_value("echo ready", "bash", "bash")
    prepared = prepare_proc_script(
        {
            "schema_version": proc_dispatch_wire_schema_version(),
            "logical_id": "unit-1",
            "fingerprint": "fp",
            "code": {
                "schema_version": 1,
                "source": code.source,
                "language": code.language,
                "digest": code.digest,
                "preview": code.preview,
            },
            "work_dir": str(work),
            "python_executable": sys.executable,
            "workspace": False,
            "declared_cwd": str(tmp_path),
            "source_cwd": str(tmp_path),
            "proc_id": "proc-mode",
        }
    )
    mode = stat.S_IMODE(Path(str(prepared["script_path"])).stat().st_mode)
    assert mode == 0o600
    assert prepared["argv"][:3] == ["/bin/bash", "--noprofile", "--norc"]
