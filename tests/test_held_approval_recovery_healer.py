"""Automatic healer behavior for held approvals."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.agent.staged_handoff import STAGED_HANDOFF_RECEIPT_FILENAME
from sase.axe.run_agent_exec_staged_recovery import recover_staged_handoff
from tests._agent_auto_restart_healer_helpers import (
    healer_quiet_notifications as healer_quiet_notifications,
    healer_tmp_home as healer_tmp_home,
)
from tests._held_approval_recovery_helpers import (
    NAME,
    held_approval_project as held_approval_project,
    hold_approval,
)
from tests._held_handoff_helpers import STAGED_ID, read_json, write_json, write_receipt
from tests.test_agent_auto_restart_readopt import _heal, _Recovery


@pytest.mark.parametrize("signature", [False, True])
def test_healer_reopens_only_the_gate(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    quiet_notifications: dict[str, list],
    signature: bool,
) -> None:
    origin = hold_approval(project)
    if signature:
        _record_argument_error(origin, monkeypatch)
    outcome = _heal(
        origin,
        _Recovery(
            lambda path: recover_staged_handoff(
                str(path), mode="repaired", expected_staged_id=STAGED_ID
            )
        ),
    )
    assert outcome.action == "readopted", outcome
    assert (
        read_json(origin / STAGED_HANDOFF_RECEIPT_FILENAME)["refs"]["gate_id"]
        == STAGED_ID
    )
    assert read_json(origin / "done.json")["outcome"] == "failed"


def _record_argument_error(origin: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.axe import source_skew
    from sase.axe.run_agent_runner_errors import record_runner_error
    from sase.axe.run_agent_runner_finalize import write_error_done_marker
    from sase.notification_gates.models import GateError
    from tests.axe._test_runner_failure_facts_done import _error_context

    monkeypatch.setattr(
        source_skew, "_source_revision_changed", lambda: ("before", "after")
    )
    monkeypatch.setattr(
        "sase.axe.run_agent_runner_errors.current_lifecycle_phase", lambda: "handoff"
    )
    marker = MagicMock()
    monkeypatch.setattr("sase.axe.run_agent_runner_errors.drop_doorbell", marker)
    try:
        try:
            # Use a managed file as the actual innermost frame.
            exec(
                compile(
                    "def validate_memory_read_path(): pass\nvalidate_memory_read_path(allow_core=True)",
                    str(source_skew.__file__),
                    "exec",
                ),
                {},
            )
        except TypeError as exc:
            raise GateError(
                "decision-payload-failed",
                "plan",
                f"plan decisions failed to resolve: {exc}",
            ) from exc
    except GateError as exc:
        error, tb = record_runner_error(
            exc,
            context=dataclasses.replace(
                _error_context(origin),
                agent_name=NAME,
                workspace_dir=read_json(origin / "agent_meta.json")["workspace_dir"],
            ),
            agent_kills=MagicMock(),
            message_prefix="error",
            auto_restart_enabled=True,
            write_error_done_marker=write_error_done_marker,
        )
    marker.assert_called_once()
    done = read_json(origin / "done.json")
    assert done["error"] == error and done["traceback"] == tb
    assert (
        "allow_core" in error
        and "arguments" in done["failure_facts"]["code_swap_explanation"]
    )
    write_receipt(origin, reason=f"staged plan adoption failed: {error}")


def test_operator_and_healer_share_one_publication(project: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    origin = hold_approval(project)
    ready = Barrier(2)

    def adopt(mode: str) -> Any:
        ready.wait(timeout=10)
        return recover_staged_handoff(
            str(origin), mode=mode, expected_staged_id=STAGED_ID
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(adopt, ("explicit", "repaired")))
    operator, healer = results
    assert operator.adopted
    # Unattended recovery deliberately defers on lock contention.
    if not healer.adopted:
        assert healer.reason == "another caller owns the staged adoption lock"
        healer = recover_staged_handoff(
            str(origin), mode="repaired", expected_staged_id=STAGED_ID
        )
    assert healer.adopted and operator.already_adopted != healer.already_adopted
    assert operator.destination == healer.destination
    assert (
        len(
            [
                p
                for p in project.rglob("agent_meta.json")
                if read_json(p).get("gate_kind") == "plan"
            ]
        )
        == 1
    )


@pytest.mark.parametrize("already_reported", [True, False])
def test_probe_cannot_prove_call_signature(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    quiet_notifications: dict[str, list],
    already_reported: bool,
) -> None:
    origin = hold_approval(project)
    _record_argument_error(origin, monkeypatch)
    if already_reported:
        done = read_json(origin / "done.json")
        done.pop("recovery", None)
        write_json(origin / "done.json", done)

    def fails_again(_path: Path) -> Any:
        raise TypeError(
            "validate_memory_read_path() got an unexpected keyword argument 'allow_core'"
        )

    recovery = _Recovery(fails_again)
    assert _heal(origin, recovery).action == "declined"
    assert _heal(origin, recovery).action == "declined"
    assert len(recovery.calls) == 1
    assert not quiet_notifications["relaunch"]
    notices = quiet_notifications["escalation"] + quiet_notifications["resurface"]
    assert len(notices) == (0 if already_reported else 1)
    if notices:
        assert "readopt" in str(notices) and "arguments" in str(notices)
