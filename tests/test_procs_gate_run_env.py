"""Gate decision-run procs are gate-owned end to end (supervisor and child)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.env_contracts import SASE_GATE_RUN_ID_ENV, SASE_LAUNCH_SCRATCH_KEY_ENV
from sase.ops.names import GATE_ANSWER
from sase.procs.request import ProcSubmitRequest
from sase.procs.runtime import proc_request_sidecar_path, write_json_atomic
from sase.procs.spawn import _supervisor_env
from sase.procs.submission import _with_operation_paths
from sase.procs.supervisor import _child_environment


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setenv(SASE_LAUNCH_SCRATCH_KEY_ENV, "submitting-agent-key")
    monkeypatch.delenv(SASE_GATE_RUN_ID_ENV, raising=False)


def _request(argv: list[str], operation: str) -> ProcSubmitRequest:
    return ProcSubmitRequest(
        argv=argv, label="test", cwd="/tmp", origin="test", operation=operation
    )


@pytest.mark.parametrize("id_flag", ["--id", "-i"])
def test_gate_answer_proc_requests_the_gate_marker(id_flag: str) -> None:
    request = _request(
        ["sase", "gate", "answer", id_flag, "gate-1", "--no-detach", "--json"],
        GATE_ANSWER,
    )

    env = _with_operation_paths(request, proc_id="proc-1").env

    assert env is not None
    assert env[SASE_GATE_RUN_ID_ENV] == "gate-1"


def test_other_operations_are_not_marked() -> None:
    request = _request(["sase", "bead", "close", "--id", "x"], "bead.close")

    env = _with_operation_paths(request, proc_id="proc-1").env

    assert env is not None
    assert SASE_GATE_RUN_ID_ENV not in env


def _proc() -> Any:
    return SimpleNamespace(proc_id="proc-1", log_path="/tmp/proc.log", session_id="")


def test_marked_child_drops_the_submitter_scratch_key() -> None:
    env = _child_environment(_proc(), {SASE_GATE_RUN_ID_ENV: "gate-1"})

    assert env[SASE_GATE_RUN_ID_ENV] == "gate-1"
    assert SASE_LAUNCH_SCRATCH_KEY_ENV not in env


def test_unmarked_child_keeps_the_submitter_scratch_key() -> None:
    env = _child_environment(_proc(), {"OTHER": "1"})

    assert env[SASE_LAUNCH_SCRATCH_KEY_ENV] == "submitting-agent-key"
    assert SASE_GATE_RUN_ID_ENV not in env


def test_marked_proc_supervisor_is_gate_owned_too() -> None:
    write_json_atomic(
        proc_request_sidecar_path("proc-1"),
        {"env": {SASE_GATE_RUN_ID_ENV: "gate-1"}},
    )

    env = _supervisor_env("proc-1")

    assert env[SASE_GATE_RUN_ID_ENV] == "gate-1"
    assert SASE_LAUNCH_SCRATCH_KEY_ENV not in env


def test_unmarked_proc_supervisor_keeps_the_submitter_scratch_key() -> None:
    write_json_atomic(proc_request_sidecar_path("proc-2"), {"env": {"OTHER": "1"}})

    env = _supervisor_env("proc-2")

    assert env[SASE_LAUNCH_SCRATCH_KEY_ENV] == "submitting-agent-key"
    assert SASE_GATE_RUN_ID_ENV not in env
