"""The host looks for agents that a restart cut off before it starts anything."""

from __future__ import annotations

import signal
import threading
from pathlib import Path

import pytest

from sase.reboot import recovery
from sase.reboot.store import RebootStore
from sase.service import host_lifecycle
from sase.service.control import ServiceHostLock
from sase.service.host import _ServiceHost
from sase.service.host_lifecycle import run_host
from tests.service.service_host_scenario_helpers import (
    _compose,
    _preserved_host_globals,
)


@pytest.fixture
def steps(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> list[str]:
    """What a host does when it starts, in order."""
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SASE_SERVICE_ENV", raising=False)
    monkeypatch.setattr(
        "sase.service.host_state.load_service_config", lambda: _compose({})
    )
    seen: list[str] = []
    register = host_lifecycle._register_account_host

    def registered() -> object:
        seen.append("register")
        return register()

    monkeypatch.setattr(host_lifecycle, "_register_account_host", registered)
    return seen


def _start_and_stop(monkeypatch: pytest.MonkeyPatch, steps: list[str]) -> int:
    """Run a host until it has started its children once."""
    host = _ServiceHost()
    reconcile = host._reconcile_once

    def reconcile_and_stop() -> None:
        steps.append("reconcile")
        reconcile()
        host._running = False

    monkeypatch.setattr(host, "_reconcile_once", reconcile_and_stop)
    with _preserved_host_globals():
        return run_host(host, 30.0)


def test_the_look_comes_between_the_lock_and_the_first_child(
    steps: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    def look(store: RebootStore, *, seconds: float) -> None:
        # No second host can do the same at this moment.
        assert ServiceHostLock.acquire(blocking=False) is None
        assert 0 < seconds <= 15
        steps.append("look")

    monkeypatch.setattr(recovery, "look_after_boot", look)

    assert _start_and_stop(monkeypatch, steps) == 0
    assert steps == ["register", "look", "reconcile"]


def test_the_first_start_notes_the_boot(
    steps: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _start_and_stop(monkeypatch, steps) == 0

    state = RebootStore().read()
    assert state is not None and state.record is None


@pytest.mark.parametrize("trouble", ["raises", "hangs"])
def test_the_host_starts_whatever_happens_to_the_look(
    steps: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    trouble: str,
) -> None:
    go_on = threading.Event()

    def look(*_args: object) -> list[str]:
        if trouble == "raises":
            raise OSError("no such luck")
        go_on.wait(30)
        return []

    monkeypatch.setattr(recovery, "_look", look)
    monkeypatch.setattr(host_lifecycle, "_RESTART_LOOK_SECONDS", 0.2)
    before = signal.getsignal(signal.SIGTERM)

    assert _start_and_stop(monkeypatch, steps) == 0
    go_on.set()

    assert steps == ["register", "reconcile"]
    problem = "no such luck" if trouble == "raises" else "it is not done yet"
    assert f"left to the reboot_recovery job: {problem}" in capsys.readouterr().err
    assert signal.getsignal(signal.SIGTERM) is before


def test_a_machine_that_does_not_name_its_boot_is_left_alone(
    steps: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr("sase.core.process_identity.current_boot_id", lambda: "")

    assert _start_and_stop(monkeypatch, steps) == 0
    assert RebootStore().read() is None
    assert "reboot_recovery" not in capsys.readouterr().err
