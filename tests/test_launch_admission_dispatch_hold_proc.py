"""Hold-carrying proc dispatch: self-hold bypass and queue priority."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.agent.proc_capacity_admission import evaluate_proc_capacity_admission
from sase.core.agent_launch_wire import HoldFieldsWire
from sase.core.runner_slots import HOLD_ARMER_WAIT_PRIORITY
from sase.feature_flags import override_flags
from tests._launch_admission_helpers import (
    plan as _plan,
    proc_unit as _proc_unit,
    run_plan as _run_plan,
)


def test_hold_carrying_proc_does_not_block_on_its_own_future_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    dispatched: list[str] = []

    with override_flags():
        progress, _ = _run_plan(
            tmp_path,
            _plan(
                _proc_unit(
                    "unit-1",
                    tmp_path,
                    hold=HoldFieldsWire(future=True),
                )
            ),
            request_id="req-proc-self-hold",
            proc_dispatcher=lambda unit, fingerprint: (
                dispatched.append(fingerprint) or (True, "proc-self", None, [])
            ),
        )

    assert progress.admission_complete is True
    assert progress.summary is not None
    assert progress.summary.launched == 1
    assert len(dispatched) == 1


def test_hold_carrying_proc_queue_uses_implied_priority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    captured: dict[str, object] = {}
    unit = _proc_unit(
        "unit-1",
        tmp_path,
        queue_capacity=1,
        hold=HoldFieldsWire(future=True),
    )

    def snapshot(*args: object, **kwargs: object) -> dict[str, object]:
        del args
        captured["candidate"] = kwargs["candidate"]
        return {}

    with (
        patch(
            "sase.agent.proc_capacity_admission.runner_capacity_snapshot",
            side_effect=snapshot,
        ),
        patch(
            "sase.axe.run_agent_wait_slot_candidate.require_candidate_decision",
            return_value={"decision": "acquire_capacity", "blockers": []},
        ),
        patch("sase.config.core.get_max_running_agents", return_value=1),
    ):
        decision = evaluate_proc_capacity_admission(
            unit,
            admission_dir=tmp_path / "admission",
            request_id="req-proc-priority",
            selected_project="sase",
            requested_at="2026-09-17T00:00:00+00:00",
            eligible_since=None,
            now=datetime.fromisoformat("2026-09-17T00:00:00+00:00"),
        )

    assert decision.admitted is True
    candidate = captured["candidate"]
    assert isinstance(candidate, dict)
    assert candidate["wait_priority"] == HOLD_ARMER_WAIT_PRIORITY


def test_hold_carrying_proc_preserves_authored_priority(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    captured: dict[str, object] = {}
    unit = _proc_unit(
        "unit-1",
        tmp_path,
        queue_capacity=1,
        wait_priority=7,
        hold=HoldFieldsWire(future=True),
    )

    def snapshot(*args: object, **kwargs: object) -> dict[str, object]:
        del args
        captured["candidate"] = kwargs["candidate"]
        return {}

    with (
        patch(
            "sase.agent.proc_capacity_admission.runner_capacity_snapshot",
            side_effect=snapshot,
        ),
        patch(
            "sase.axe.run_agent_wait_slot_candidate.require_candidate_decision",
            return_value={"decision": "acquire_capacity", "blockers": []},
        ),
        patch("sase.config.core.get_max_running_agents", return_value=1),
    ):
        decision = evaluate_proc_capacity_admission(
            unit,
            admission_dir=tmp_path / "admission",
            request_id="req-proc-authored-priority",
            selected_project="sase",
            requested_at="2026-09-17T00:00:00+00:00",
            eligible_since=None,
            now=datetime.fromisoformat("2026-09-17T00:00:00+00:00"),
        )

    assert decision.admitted is True
    candidate = captured["candidate"]
    assert isinstance(candidate, dict)
    assert candidate["wait_priority"] == 7
