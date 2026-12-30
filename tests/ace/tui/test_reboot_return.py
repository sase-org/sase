"""Local restart history, revalidation, and turn selection from Details."""

from __future__ import annotations

import asyncio
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from textual.app import App, ComposeResult
from textual.widgets import OptionList, Static

from sase.ace.tui.actions.agent_workflow._leader_mode import LeaderModeMixin
from sase.ace.tui.actions.event_refresh import _reboot
from sase.ace.tui.actions.event_refresh._reboot import RebootReturnMixin
from sase.ace.tui.actions.event_refresh._surface_tokens import (
    probe_reboot_token,
    probe_surface_tokens,
)
from sase.ace.tui.commands.catalog import build_command_catalog
from sase.ace.tui.commands.execute import execute_command
from sase.ace.tui.keymaps import load_keymap_registry
from sase.ace.tui.modals.reboot_details import RebootDetailsModal
from sase.ace.tui.widgets import reboot_line
from sase.ace.tui.widgets.reboot_line import RebootLine, _restart_line
from sase.core.machine_restart_facade import begin_planned_restart
from sase.reboot.store import RebootStore
from sase.reboot.summary import RestartSummary, read_restart_summary
from tests._reboot_helpers import Machine

from ._event_handlers_dirty_flags_helpers import _FakeApp
from ._reboot_fixtures import NOW, status, summary


def test_line_visibility_and_progress(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reboot_line, "local_now", lambda: NOW)
    back = status("one", "back")
    paused = status("two", "paused")
    needs = status("three", "needs_you")
    starting = status("four", "pending")

    def line(view: RestartSummary, width: int = 120) -> str:
        return _restart_line(view, ",b", width).plain

    assert not line(RestartSummary("none"))
    for phase in ("preparing", "pausing", "rebooting"):
        assert "⏻ athena is about to restart" in line(summary(phase))
    assert "still looking" in line(summary("recovering", looking=True))
    progress = summary("recovering", back, needs, starting)
    assert "athena restarted 10:37 · 1 of 3 back · 1 starting · 1 needs you" in line(
        progress
    )
    assert "2026-05-08 10:37" in line(
        replace(progress, booted_at=progress.booted_at - 86400)
    )
    assert "1 paused" in line(summary("settled", paused, seen=True))
    assert "1 needs you" in line(summary("settled", needs))
    assert not line(summary("settled", needs, seen=True))
    assert not line(summary("settled", back))
    assert "Reboot of athena was called off · 1 of 2 continued" in line(
        summary("canceling", back, starting, seen=True)
    )
    canceled = summary("canceled", back, note="The machine stayed up.")
    assert "1 of 1 continued · The machine stayed up." in line(canceled)
    assert "The machine stayed up." in line(canceled, 80)
    assert not line(replace(canceled, seen=True))
    assert "Cannot read the restart record · sase reboot status" in line(
        RestartSummary("error")
    )
    for width in (42, 55, 65, 80, 120):
        short = _restart_line(progress, ",b", width)
        assert short.cell_len == width
        assert "athena" in short.plain and "1 needs you" in short.plain
        assert short.plain.endswith(",b Details")
    for width in (0, 5):
        assert _restart_line(progress, ",b", width).plain == "⏻ … · 1 needs you  ,b"


def test_restart_scan_to_settlement(monkeypatch: pytest.MonkeyPatch) -> None:
    machine = Machine(monkeypatch)
    machine.restart("a")
    assert not read_restart_summary().visible
    machine.restart("b")
    assert read_restart_summary().looking
    with machine.store.change("boot-b") as change:
        change.retire_boots()
    view = read_restart_summary()
    assert view.visible and not view.looking
    machine.advance({"event": "settled"})
    view = read_restart_summary()
    assert view.finished and not view.visible


def test_counts_use_current_and_carried_turns_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.reboot.state import CarriedAgent, RebootState, Turn
    from sase.reboot.status import agent_statuses
    from sase.reboot.summary import _restart_summary

    machine = Machine(monkeypatch)
    machine.restart("a")
    state = machine.restart("b")
    assert state.record
    rows = {
        "/monitor": {
            "name": "watch",
            "state": "back",
            "how": "hand_over",
            "reason": "command_cut_off",
        },
        "/paused": {
            "name": "review",
            "state": "needs_you",
            "reason": "repeated_restart",
        },
        "/stopped": {
            "name": "stopped",
            "state": "left_alone",
            "after": "stay_stopped",
            "reason": "user_stop",
        },
        "/untouched": {
            "name": "unchanged",
            "state": "left_alone",
            "reason": "finished",
        },
        "/same": {"name": "still-waiting", "state": "listed", "reason": "waiting"},
    }
    carried = {
        key: CarriedAgent(
            "boot-a", {"name": key[1:], "state": "pending", "reason": "queued"}
        )
        for key in ("/older", "/same")
    }
    state = RebootState(
        state.host,
        state.boots,
        dict(state.record, agents=rows, repeated=True),
        carried=carried,
        turns={k: Turn(k, k) for k in (*rows, *carried)},
    )
    view = _restart_summary(state, agent_statuses(state), seen=False)
    assert (view.total, view.back, view.starting, view.needs_you) == (4, 1, 2, 1)
    assert len(view.rows) == 6 and view.looking
    assert dict(view.rows)["/same"].restart_id == "boot-a"


def _cancel(machine: Machine, restart_id: str) -> None:
    state = machine.state()
    previous = state.record
    record = begin_planned_restart(
        restart_id=restart_id,
        host=state.host,
        boot_id=state.boot.boot_id,
        at=machine.now,
        previous=previous,
    )
    with machine.store.change(previous["restart_id"] if previous else None) as change:
        change.begin_restart(record)
        change.advance(
            [
                {"event": "cancel_began", "note": "Machine stayed up."},
                {"event": "canceled"},
            ]
        )


class _App(LeaderModeMixin, RebootReturnMixin, App[None]):
    def __init__(self) -> None:
        super().__init__()
        self._keymap_registry = load_keymap_registry({})
        self._last_completed_surface_tokens = {}
        self.current_tab = "agents"
        self._agents = []
        self._jump_to_node_identity = Mock(return_value=True)

    def compose(self) -> ComposeResult:
        yield RebootLine(id="reboot-line")

    def _refresh_current_tab(self) -> None:
        pass

    async def wait_refresh(self) -> None:
        await asyncio.gather(*getattr(self, "_reboot_tasks", ()))


async def test_open_details_marks_only_this_restart_seen(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine = Machine(monkeypatch)
    machine.restart("a")
    _cancel(machine, "first")
    app = _App()
    async with app.run_test() as pilot:
        await app._refresh_reboot()
        await pilot.pause()
        assert app.query_one(RebootLine).display
        await pilot.click("#reboot-line")
        await app.wait_refresh()
        assert isinstance(app.screen, RebootDetailsModal)
        assert "Machine stayed up." in str(
            app.screen.query_one("#reboot-headline", Static).content
        )
        await pilot.press("escape")
        assert not app.query_one(RebootLine).display
    assert not read_restart_summary().visible
    assert machine.store.seen_path.suffix != ".json"
    newer = _App()
    async with newer.run_test():
        await newer._refresh_reboot()
        assert not newer.query_one(RebootLine).display
        _cancel(machine, "second")
        await newer._refresh_reboot()
        assert newer.query_one(RebootLine).display
    assert machine.store.mark_seen("second")
    machine.store.seen_path.write_bytes(b"\xff")
    assert read_restart_summary().visible


async def test_a_cancellation_shown_by_the_reboot_screen_is_not_repeated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine = Machine(monkeypatch)
    machine.restart("a")
    _cancel(machine, "first")
    app = _App()
    async with app.run_test():
        await app._refresh_reboot()
        assert app.query_one(RebootLine).display
        app.acknowledge_reboot("first")
        await app.wait_refresh()
        assert not app.query_one(RebootLine).display
        _cancel(machine, "second")
        await app._refresh_reboot()
        assert app.query_one(RebootLine).display


async def test_tick_probes_without_reading_and_retries_a_bad_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    machine = Machine(monkeypatch)
    machine.restart("a")
    machine.restart("b")
    app = _FakeApp(watcher_active=True)
    app._show_reboot_summary = Mock()
    reads = []
    original = RebootStore.read

    def read(store: RebootStore):
        reads.append(threading.get_ident())
        return original(store)

    monkeypatch.setattr(RebootStore, "read", read)
    app._probed_surface_tokens = replace(
        app._probed_surface_tokens, reboot=probe_reboot_token()
    )
    app._startup_deferred_loads_released = False
    await app._run_auto_refresh()
    assert not reads
    app._startup_deferred_loads_released = True
    await app._run_auto_refresh()
    await app._run_auto_refresh()
    assert len(reads) == 1 and reads[0] != threading.get_ident()
    assert app._show_reboot_summary.call_args.args[0].looking
    saved = machine.store.path.read_bytes()
    machine.store.path.write_text("private damage")
    app._probed_surface_tokens = replace(
        app._probed_surface_tokens, reboot=probe_reboot_token()
    )
    await app._run_auto_refresh()
    assert app._show_reboot_summary.call_count == 1
    await app._run_auto_refresh()
    assert app._show_reboot_summary.call_args.args[0].kind == "error"
    machine.store.path.write_bytes(saved)
    app._probed_surface_tokens = replace(
        app._probed_surface_tokens, reboot=probe_reboot_token()
    )
    await app._run_auto_refresh()
    assert app._show_reboot_summary.call_args.args[0].looking
    assert len(reads) == 4


def test_probe_includes_marker_and_hijack_directory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.core.paths import sase_subdir

    store = RebootStore()
    first = probe_surface_tokens().token_for("reboot")
    assert store.mark_seen("test")
    second = probe_reboot_token()
    assert first != second
    directory = sase_subdir("agent_hijacks")
    directory.mkdir(exist_ok=True)
    (directory / "held.json").write_text("{}")
    monkeypatch.setattr(
        Path, "open", lambda *a, **kw: pytest.fail("probe opened a file")
    )
    assert probe_reboot_token() != second


@pytest.mark.parametrize("opener", ["leader", "palette"])
async def test_details_without_history(opener: str) -> None:
    app = _App()
    async with app.run_test() as pilot:
        if opener == "leader":
            app._handle_leader_key("b")
        else:
            command = next(
                c
                for c in build_command_catalog(app._keymap_registry)
                if c.id == "leader.reboot_details"
            )
            assert command.label == "Show what came back after the reboot"
            execute_command(app, command)
        await pilot.pause()
        await app.wait_refresh()
        assert isinstance(app.screen, RebootDetailsModal)
        assert "No restart recorded" in str(
            app.screen.query_one("#reboot-headline", Static).content
        )


@pytest.mark.parametrize("loaded", [True, False])
async def test_details_follow_turns_and_jump_only_to_exact_turn(
    monkeypatch: pytest.MonkeyPatch,
    loaded: bool,
) -> None:
    app = _App()
    app.notify = Mock()
    app._agents = [
        SimpleNamespace(
            is_clan_container=False,
            agent_name="two",
            identity="target",
            display_name="two",
            artifacts_dir="/turn/two" if loaded else "/turn/reused",
        ),
    ]
    first = status(
        "one",
        "needs_you",
        "Commit interrupted.",
        finishing=True,
        expires_at=1800000000,
        warning_error="Could not send mail",
    )
    second = status(
        "two", "paused", "Waiting for you.", command="sase reboot resume two"
    )
    view = summary("recovering", first, second, seen=True)
    monkeypatch.setattr(_reboot, "read_restart_summary", lambda: view)
    async with app.run_test() as pilot:
        app.action_show_reboot_details()
        await pilot.pause()
        await app.wait_refresh()
        modal = app.screen
        options = modal.query_one(OptionList)
        entry = options.highlighted_option.prompt.plain
        for word in (
            "Commit interrupted",
            "unfinished commit",
            "expires",
            "Could not send mail",
        ):
            assert word in entry
        await pilot.press("j", "k", "j")
        assert options.highlighted_option.id == "/turn/two"
        view = summary("settled", replace(first, status="back"), second, seen=True)
        RebootStore().mark_seen("changed")
        await app._refresh_reboot()
        assert app.screen is modal and options.highlighted_option.id == "/turn/two"
        assert options.highlighted == 1
        await pilot.press("enter")
        assert app.screen is not modal
        if loaded:
            app._jump_to_node_identity.assert_called_once_with(
                "target", name="two", subject="Agent"
            )
        else:
            app._jump_to_node_identity.assert_not_called()
            assert (
                "not loaded. Run sase reboot resume two" in app.notify.call_args.args[0]
            )
