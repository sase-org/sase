"""Live execution and helper-contract tests for stand-alone `%proc` dispatch.

Split from ``tests.test_launch_proc_runtime``; the original module
re-exports these tests so its import path keeps working.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from sase.agent.launch_proc_runtime import dispatch_proc_unit
from sase.core.agent_launch_facade import (
    parse_proc_duration_seconds,
    proc_dispatch_wire_schema_version,
    resolve_proc_execution_cwd,
    sanitized_proc_env,
    validate_proc_workspace_intent,
    validate_standalone_named_proc_name,
    prompt_proc_origin,
)
from sase.legacy_xprompt_names import PROMPT_PROC_ORIGIN
from sase.procs import wait_for_proc
from sase.procs.runtime import proc_runtime_dir
from tests._launch_proc_runtime_helpers import proc_unit

__all__ = [
    "test_bash_proc_runs_without_agent_artifacts",
    "test_duplicate_fingerprint_does_not_spawn_a_second_child",
    "test_prepared_script_mode_is_private",
    "test_proc_metadata_preserves_label_provenance_through_prepare",
    "test_python_proc_uses_sase_interpreter",
    "test_rust_helpers_cover_workspace_cwd_and_env_contracts",
    "test_timeout_settles_without_agent_slots",
]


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
    unit = proc_unit(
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


def test_proc_metadata_preserves_label_provenance_through_prepare(
    monkeypatch: Any, tmp_path: Path
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    unit = proc_unit(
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
    unit = proc_unit(source, language="python", cwd=str(tmp_path))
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


def test_duplicate_fingerprint_does_not_spawn_a_second_child(
    monkeypatch: Any, tmp_path: Path
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    unit = proc_unit("sleep 2", cwd=str(tmp_path), proc_name="once")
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
    unit = proc_unit("sleep 8", cwd=str(tmp_path), timeout="1s")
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
