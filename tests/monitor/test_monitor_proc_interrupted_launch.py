"""A proc-backed settlement resumed after its supervisor died mid-launch."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import sase.monitor.launch_evidence as launch_evidence_module
from sase.monitor.launch_evidence import FOLLOWUP_DISPATCH_GRACE_SECONDS
from sase.monitor.proc_adapter import settle_monitor_artifacts, settle_monitor_followup

from ._settlement_recovery import BOUNDARIES, CHILD_NAME, Settlement, make_settlement


class _Clock:
    """A clock that only a sleep moves, so a wait takes no real time."""

    def __init__(self, on_sleep: Callable[[], None] | None = None) -> None:
        self.slept = 0.0
        self._started = datetime.now(UTC)
        self._on_sleep = on_sleep

    def sleep(self, seconds: float) -> None:
        self.slept += seconds
        if self._on_sleep is not None:
            self._on_sleep()

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            launch_evidence_module,
            "time",
            SimpleNamespace(monotonic=lambda: self.slept, sleep=self.sleep),
        )
        monkeypatch.setattr(
            launch_evidence_module,
            "_utc_now",
            lambda: self._started + timedelta(seconds=self.slept),
        )


@pytest.fixture
def settlement(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Settlement:
    return make_settlement(tmp_path, monkeypatch)


def _settle_until(settlement: Settlement, boundary: str) -> dict[str, Any]:
    """Run the proc checkpoints until *boundary*, then die; return their state."""
    state: dict[str, Any] = {
        "artifacts_dir": settlement.artifacts_dir,
        "proc_id": "abc123def456",
        "status": "error",
        "termination_reason": "exit",
        "exit_code": 1,
    }
    settle_monitor_artifacts(state)
    with settlement.monkeypatch.context() as patch:
        BOUNDARIES[boundary](patch)
        with pytest.raises(BaseException) as died:
            settle_monitor_followup(state)
    assert not isinstance(died.value, Exception), died.value
    return state


def test_a_dispatch_that_never_spawned_is_fenced_after_the_wait(
    settlement: Settlement, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _settle_until(settlement, "delivery-dispatching")
    clock = _Clock()
    clock.install(monkeypatch)

    settle_monitor_followup(state)

    assert 0 < clock.slept <= FOLLOWUP_DISPATCH_GRACE_SECONDS
    assert settlement.spawns == []
    assert settlement.delivery["disposition"] == "needs_attention"
    assert state["followup_outcome"] == "not-launchable"
    assert settlement.done["monitor_state"] == "failed"
    assert settlement.done["monitor_followup_outcome"] == "not-launchable"
    assert (
        "sase monitor resume abc123 -m MODEL"
        in settlement.done["monitor_followup_error"]
    )
    assert settlement.workflow_status == "completed"


def test_a_spawned_followup_is_recorded_without_a_second_spawn(
    settlement: Settlement, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = _settle_until(settlement, "spawned")
    clock = _Clock()
    clock.install(monkeypatch)

    settle_monitor_followup(state)

    assert clock.slept == 0
    assert len(settlement.spawns) == 1
    assert state["followup_outcome"] == "launched"
    assert settlement.done["monitor_followup_outcome"] == "launched"
    assert settlement.meta["monitor_followup_agent"] == CHILD_NAME


def test_a_child_that_shows_up_during_the_wait_is_kept(
    settlement: Settlement, monkeypatch: pytest.MonkeyPatch
) -> None:
    settlement.child_registers = False
    state = _settle_until(settlement, "spawned")
    clock = _Clock(on_sleep=settlement.child_adopts)
    clock.install(monkeypatch)

    settle_monitor_followup(state)

    assert clock.slept == 1.0
    assert len(settlement.spawns) == 1
    assert settlement.delivery["disposition"] == "acknowledged"
    assert settlement.done["monitor_followup_outcome"] == "launched"


def test_a_first_settlement_never_waits(
    settlement: Settlement, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = _Clock()
    clock.install(monkeypatch)
    state: dict[str, Any] = {
        "artifacts_dir": settlement.artifacts_dir,
        "proc_id": "abc123def456",
        "status": "success",
        "termination_reason": "success",
        "exit_code": 0,
    }
    settle_monitor_artifacts(state)

    settle_monitor_followup(state)

    assert clock.slept == 0
    assert len(settlement.spawns) == 1
    assert settlement.done["monitor_followup_outcome"] == "launched"
