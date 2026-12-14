"""Hold-rebinding and project-routing tests for stand-alone `%proc` dispatch.

Split from ``tests.test_launch_proc_runtime``; the original module
re-exports these tests so its import path keeps working.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.launch_hold import LaunchHoldError
from sase.agent.launch_proc_runtime import dispatch_proc_unit
from sase.core.agent_hold_facade import (
    arm_agent_hold,
    list_agent_holds_without_liveness,
)
from sase.core.agent_launch_wire import HoldFieldsWire
from sase.legacy_xprompt_names import PROMPT_PROC_ORIGIN
from sase.procs import wait_for_proc
from sase.procs.models import (
    DETACHED_PROC_KIND,
    PROC_LIFECYCLE_NAMED_PROC,
    Proc,
)
from tests._launch_proc_runtime_helpers import proc_unit

__all__ = [
    "test_proc_dispatch_rebinds_launch_hold_and_settlement_releases_it",
    "test_proc_dispatch_releases_launch_hold_when_rebind_fails",
    "test_proc_dispatch_releases_rebound_hold_when_proc_is_already_terminal",
    "test_proc_is_submitted_for_its_own_project",
]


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
    unit = proc_unit(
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
        proc_unit("true", workspace=True, selected_project=unit_project),
        "fp-own-project",
        {"selected_project": "sase", "source_cwd": str(tmp_path)},
    )

    assert submitted == [expected]


def test_proc_dispatch_releases_launch_hold_when_rebind_fails(
    tmp_path: Path,
) -> None:
    unit = proc_unit(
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
    unit = proc_unit(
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
