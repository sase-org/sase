"""Drive the real reboot operation from Textual against one simulated agent."""

from __future__ import annotations

import signal
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pytest

from sase.ace.testing.wait import wait_for
from sase.ace.tui.modals import _reboot_session, reboot_modal
from sase.reboot import operation
from sase.reboot.helper import RebootHelperError
from tests._reboot_operation_helpers import World, other
from tests.ace.tui._reboot_screen import ScreenApp
from tests.test_reboot_operation import work as work
from tests.test_reboot_successor import Paused


@pytest.fixture
def machine(work: Paused, monkeypatch: pytest.MonkeyPatch) -> World:
    world = World(work.machine)
    monkeypatch.setattr(
        reboot_modal, "preview_reboot", lambda: world.preview(work.machine.store)
    )
    monkeypatch.setattr(_reboot_session, "run_reboot", world.run)

    @contextmanager
    def suspend(*args: Any, **kwargs: Any) -> Iterator[None]:
        assert threading.current_thread() is threading.main_thread()
        world.log.append("suspended")
        try:
            yield
        finally:
            world.log.append("resumed")

    monkeypatch.setattr(_reboot_session, "suspend_for_external_tool", suspend)
    return world


@pytest.mark.parametrize(
    ("trouble", "reason"),
    [
        ("interrupt", "You called it off."),
        ("wrong", "Authentication failed."),
        ("terminal", "Cannot give sudo control of this terminal."),
    ],
)
async def test_password_handoff(
    machine: World,
    work: Paused,
    trouble: str,
    reason: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original = signal.getsignal(signal.SIGINT)
    before = work.machine.store.path.read_bytes()

    def password() -> None:
        assert threading.current_thread() is not threading.main_thread()
        assert machine.log[-2:] == ["suspended", "helper"]
        if trouble == "interrupt":
            handler = signal.getsignal(signal.SIGINT)
            assert callable(handler) and handler is not original
            handler(signal.SIGINT, None)
        else:
            raise RebootHelperError("Authentication failed.")

    def unavailable(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("no terminal")

    if trouble == "terminal":
        monkeypatch.setattr(_reboot_session, "suspend_for_external_tool", unavailable)
    machine.on_authentication = password
    app = ScreenApp()
    async with app.run_test() as pilot:
        app.action_reboot()
        await wait_for(pilot, lambda: "working" in app.body())
        await pilot.press("y")
        await wait_for(pilot, lambda: reason in app.body())
        assert signal.getsignal(signal.SIGINT) is original
        await pilot.press("escape")
        assert app.active_reboot is None
    # Nothing was recorded, so there is nothing to acknowledge.
    assert not app.acknowledged
    assert ("helper" in machine.log) == (trouble != "terminal")
    assert ("resumed" in machine.log) == (trouble != "terminal")
    assert not machine.helper.orders and not work.txn.provider_calls
    assert before == work.machine.store.path.read_bytes()


@pytest.mark.parametrize("stop", ["escape", "helper", "unmount"])
async def test_new_risk_during_preview(machine: World, work: Paused, stop: str) -> None:
    app = ScreenApp()
    async with app.run_test() as pilot:
        app.action_reboot()
        await wait_for(pilot, lambda: "working" in app.body())
        machine.others.append(other("late-arrival", "risk"))
        await pilot.press("y")
        await wait_for(pilot, lambda: "proceed anyway" in app.keys(), timeout=10)
        assert "late-arrival" in app.body() and "Local work changed" in app.body()
        assert "resumed" in machine.log
        if stop == "helper":
            machine.lose_helper()
            await wait_for(pilot, lambda: "helper ended early" in app.body())
            assert "proceed anyway" not in app.keys()
        elif stop == "escape":
            await pilot.press("escape")
            await wait_for(pilot, lambda: "Reboot canceled" in app.body())
        # Otherwise leave the app with the question still open.
    assert machine.record_state() == "canceled"
    record = work.machine.state().record
    assert record
    # Only what the screen has shown counts as seen.
    assert app.acknowledged == ([] if stop == "unmount" else [record["restart_id"]])
    assert not machine.helper.orders and not machine.holds()
    assert work.row()["state"] in {"listed", "back"}


async def test_pause_cancels_and_continues_agent(
    machine: World, work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    entered, release = threading.Event(), threading.Event()
    pause = operation.pause_turn

    def slow(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        assert release.wait(timeout=10)
        return pause(*args, **kwargs)

    monkeypatch.setattr(operation, "pause_turn", slow)
    app = ScreenApp()
    async with app.run_test() as pilot:
        app.action_reboot()
        await wait_for(pilot, lambda: "working" in app.body())
        await pilot.press("y")
        try:
            await wait_for(
                pilot,
                lambda: entered.is_set() and "0 of 1 saved" in app.body(),
                timeout=10,
            )
            await pilot.press("ctrl+c")
            assert "Calling off" in app.body()
        finally:
            release.set()
        await wait_for(pilot, lambda: "1 continued" in app.body(), timeout=15)
        assert len(app.acknowledged) == 1
    assert not machine.helper.orders and not machine.holds()
    assert work.row()["state"] == "back" and len(work.txn.provider_calls) == 1
