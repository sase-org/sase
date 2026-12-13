"""Launch-hold release when dispatch never happens."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.core.agent_hold_facade import list_agent_holds_without_liveness
from sase.core.agent_launch_wire import (
    HoldFieldsWire,
    LaunchConditionWire,
    LaunchUnitWire,
)
from sase.feature_flags import override_flags
from tests._launch_admission_helpers import (
    agent_unit as _agent_unit,
    code as _code,
    plan as _plan,
    run_plan as _run_plan,
)


def test_launch_hold_releases_when_unit_never_dispatches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))

    with override_flags():
        progress, _ = _run_plan(
            tmp_path,
            _plan(_agent_unit("unit-1", hold=HoldFieldsWire(future=True))),
            request_id="req-hold-release",
            agent_dispatcher=lambda unit, fingerprint: (
                False,
                None,
                "spawn failed",
                [],
            ),
        )

    assert progress.admission_complete is True
    assert progress.summary is not None
    assert progress.summary.launch_errors == 1
    assert list_agent_holds_without_liveness() == []


@pytest.mark.parametrize("phase", ["skipped", "condition_error"])
def test_launch_hold_releases_when_condition_prevents_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))

    def condition(
        unit: LaunchUnitWire,
        waited_outcomes: list[dict[str, object]],
        context: dict[str, object],
    ) -> tuple[str, str]:
        del unit, waited_outcomes, context
        return phase, "condition stopped dispatch"

    with override_flags():
        progress, _ = _run_plan(
            tmp_path,
            _plan(
                _agent_unit(
                    "unit-1",
                    condition=LaunchConditionWire(code=_code()),
                    hold=HoldFieldsWire(future=True),
                )
            ),
            request_id=f"req-hold-{phase}",
            condition_evaluator=condition,
        )

    assert progress.admission_complete is True
    assert list_agent_holds_without_liveness() == []


def test_launch_hold_releases_when_admission_is_cancelled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))

    with override_flags():
        progress, _ = _run_plan(
            tmp_path,
            _plan(_agent_unit("unit-1", hold=HoldFieldsWire(future=True))),
            request_id="req-hold-cancelled",
            cancelled=lambda: True,
        )

    assert progress.admission_complete is True
    assert list_agent_holds_without_liveness() == []
