"""Keyboard and worker contract of the reboot modal. No privileged helper."""

from __future__ import annotations

import threading
from dataclasses import replace
from typing import Any
from unittest.mock import Mock

import pytest
from textual.app import App
from textual.widgets import Static

from sase.ace.testing.wait import wait_for
from sase.ace.tui.actions.axe_quit import AxeQuitMixin
from sase.ace.tui.commands import (
    CommandContext,
    build_command_catalog,
    execute_command,
    is_command_available,
)
from sase.ace.tui.keymaps import load_keymap_registry
from sase.ace.tui.modals import _reboot_session, reboot_modal
from sase.ace.tui.modals._reboot_view import preview_text, result_text
from sase.ace.tui.modals.duration_choice_modal import DurationChoiceModal
from sase.ace.tui.modals.quit_options_modal import QuitOptionsModal
from sase.ace.tui.modals.reboot_modal import RebootModal
from sase.ace.tui.update_restart import restart_after_update_when_ready
from sase.reboot.operation_models import (
    Choice,
    Outcome,
    RebootResult,
    RebootUI,
    Stage,
    Step,
    Topic,
)
from sase.reboot.preview import preview_lines
from sase.reboot.preview_models import PreviewRow, RebootPreview
from sase.reboot.returns import ReturnResult
from sase.reboot.rollback import Rollback
from tests.ace.tui._reboot_screen import ScreenApp, preview, question


@pytest.fixture
def app(monkeypatch: pytest.MonkeyPatch) -> ScreenApp:
    monkeypatch.setattr(reboot_modal, "preview_reboot", preview)
    monkeypatch.setattr(
        _reboot_session,
        "run_reboot",
        Mock(side_effect=AssertionError("unexpected start")),
    )
    return ScreenApp()


def test_preview_groups_and_recovery_off() -> None:
    shown = preview()
    body, keys = preview_text(shown)
    for phrase in (
        "5 working",
        "8 waiting",
        "1 committing",
        "3 approvals stay open",
        "checks",
        "unknown result",
        "notes-cleanup",
        "docs",
        "remote",
    ):
        assert phrase in body.plain
    assert keys.plain == "y Reboot athena    w Let agents finish    esc Cancel"
    shown = replace(shown, recover_agents=False)
    body, _ = preview_text(shown)
    assert "Automatic recovery is off" in body.plain
    assert "continue where they were" not in body.plain
    for view in (body.plain, "\n".join(preview_lines(shown))):
        affected = view.split("Needs you afterwards")[1]
        assert "notes-cleanup" in affected
        for row in shown.rows:
            if row.group in {"pause", "keep_place", "hand_over"}:
                assert f"{row.name} — automatic recovery is off" in affected


def test_recovery_summary_counts_each_turn_once() -> None:
    rollback = Rollback(
        results=[
            ReturnResult(key, key)
            for key in ("back", "starting", "deferred", "not_started", "left")
        ],
        waiting={"starting": "queued", "deferred": "busy", "other": "busy"},
    )
    text = result_text(
        RebootResult(Outcome.FAILED, "Lost helper", started=True, rollback=rollback)
    ).plain
    assert "Lost helper" in text and "background" in text
    assert "1 continued · 1 queued · 3 still waiting · 1 needs review" in text
    assert (
        "sase reboot status"
        in result_text(RebootResult(Outcome.FAILED, started=True)).plain
    )


@pytest.mark.parametrize("key", ["4", "b", "palette"])
async def test_entry_only_previews(app: ScreenApp, key: str) -> None:
    async with app.run_test(size=(80, 24)) as pilot:
        if key == "palette":
            catalog = build_command_catalog(load_keymap_registry({}), machine="athena")
            spec = next(s for s in catalog if s.id == "reboot")
            assert (
                spec.label == "Reboot athena…"
                and not spec.key_sequence
                and not spec.key_display
            )
            for tab in ("artifacts", "agents", "services"):
                assert is_command_available(
                    spec, CommandContext(tab=tab, artifacts_subtab="files")
                )
            execute_command(app, spec)
        else:
            await pilot.press("Q")
            assert isinstance(app.screen, QuitOptionsModal)
            await pilot.press(key)
        await wait_for(
            pilot,
            lambda: isinstance(app.screen, RebootModal) and "5 working" in app.body(),
        )
        assert app.focused is None
        await pilot.press("enter", "w")
        assert isinstance(app.screen, DurationChoiceModal)
        await pilot.press("escape")
        assert isinstance(app.screen, RebootModal)
        await pilot.press("escape")
        assert not isinstance(app.screen, RebootModal)
        assert not app.draft_saved


@pytest.mark.parametrize(
    "problem",
    [
        "Agents and monitors cannot restart this machine.",
        "Run the planned restart on a Linux machine.",
        "Cannot identify the running boot.",
        "Cannot read this machine's restart record.",
        "Wait for boot recovery to finish.",
        "A restart is already active.",
        "No service unit is installed.",
        "Cannot verify boot startup.",
        "Cannot confirm persistent startup.",
        "Cannot confirm user lingering.",
    ],
)
async def test_refusal_only_offers_close(
    app: ScreenApp, monkeypatch: pytest.MonkeyPatch, problem: str
) -> None:
    monkeypatch.setattr(
        reboot_modal, "preview_reboot", lambda: replace(preview(), problems=(problem,))
    )
    async with app.run_test() as pilot:
        app.action_reboot()
        await wait_for(
            pilot, lambda: isinstance(app.screen, RebootModal) and problem in app.body()
        )
        assert app.keys() == "esc Close"
        await pilot.press("y", "w", "enter")
        assert not app.draft_saved
        await pilot.press("escape")
        assert not isinstance(app.screen, RebootModal)


async def test_loading_and_empty_machine(
    app: ScreenApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready = threading.Event()

    def load() -> RebootPreview:
        assert threading.current_thread() is not threading.main_thread()
        assert ready.wait(5)
        return RebootPreview("athena", "a", (), True, inventory_complete=True)

    monkeypatch.setattr(reboot_modal, "preview_reboot", load)
    async with app.run_test() as pilot:
        app.action_reboot()
        await pilot.press("y", "enter")
        assert "Looking" in app.body()
        ready.set()
        await wait_for(pilot, lambda: "No agents are working or waiting." in app.body())
        assert "Let agents finish" not in app.keys()
        await pilot.press("w", "enter")
        assert isinstance(app.screen, RebootModal)
        assert not app.draft_saved


@pytest.mark.parametrize(
    ("key", "seconds"), [("y", 0), ("1", 600), ("2", 1800), ("3", 3600), ("4", 7200)]
)
async def test_agreement_and_waiting(
    app: ScreenApp, monkeypatch: pytest.MonkeyPatch, key: str, seconds: int
) -> None:
    shown = preview()
    monkeypatch.setattr(reboot_modal, "preview_reboot", lambda: shown)

    def run(
        ui: RebootUI, *, agreed_preview: RebootPreview, wait_seconds: float
    ) -> RebootResult:
        assert app.draft_saved and agreed_preview is shown and wait_seconds == seconds
        assert threading.current_thread().daemon
        ui.progress(Step(Stage.CHANGED, (PreviewRow("new", "pause", "will pause"),)))
        ui.progress(Step(Stage.WAITING, (shown.rows[0],), seconds=90))
        for _ in range(100):
            if ui.canceled():
                return RebootResult(Outcome.CANCELED, "You called it off.")
            threading.Event().wait(0.05)
        raise AssertionError("cancel was not received")

    monkeypatch.setattr(_reboot_session, "run_reboot", run)
    async with app.run_test() as pilot:
        app.action_reboot()
        await wait_for(
            pilot,
            lambda: isinstance(app.screen, RebootModal) and "5 working" in app.body(),
        )
        if seconds:
            await pilot.press("w")
        await pilot.press(key)
        await wait_for(pilot, lambda: "1m 30s left" in app.body())
        assert "new (working)" in app.body() and "worker-0" in app.body()
        await pilot.press("escape")
        await wait_for(pilot, lambda: "Reboot canceled" in app.body())
        await pilot.press("escape")
        assert app.active_reboot is None


@pytest.mark.parametrize("topic", list(Topic))
@pytest.mark.parametrize("key", ["escape", "ctrl+c", "q", "Q"])
async def test_cancel_question(
    app: ScreenApp, monkeypatch: pytest.MonkeyPatch, topic: Topic, key: str
) -> None:
    def run(ui: RebootUI, **kwargs: Any) -> RebootResult:
        choice = ui.choose(question(topic), ui.canceled)
        assert choice is Choice.CANCEL and ui.canceled()
        return RebootResult(Outcome.CANCELED, "You called it off.")

    monkeypatch.setattr(_reboot_session, "run_reboot", run)
    async with app.run_test() as pilot:
        app.action_reboot()
        await wait_for(
            pilot,
            lambda: isinstance(app.screen, RebootModal) and "5 working" in app.body(),
        )
        await pilot.press("y")
        await wait_for(pilot, lambda: "update-tests" in app.body())
        assert ("[p]" in app.keys()) == (topic is not Topic.CHURN)
        assert ("[r]" in app.keys()) == (topic is not Topic.RISKS)
        await pilot.press("enter", key)
        await wait_for(pilot, lambda: "Reboot canceled" in app.body())
        assert "update-tests" not in app.body()


@pytest.mark.parametrize("finished", [True, False])
async def test_unfinished_rollback_stays_on_the_agents_tab(
    app: ScreenApp, monkeypatch: pytest.MonkeyPatch, finished: bool
) -> None:
    result = RebootResult(
        Outcome.CANCELED,
        "You called it off.",
        started=True,
        rollback=Rollback(finished=finished),
        restart_id="planned",
    )
    monkeypatch.setattr(_reboot_session, "run_reboot", lambda *a, **kw: result)
    async with app.run_test() as pilot:
        app.action_reboot()
        await wait_for(pilot, lambda: "5 working" in app.body())
        await pilot.press("y")
        await wait_for(pilot, lambda: "Reboot canceled" in app.body())
        assert ("accounted for" in app.body()) == finished
    assert app.acknowledged == (["planned"] if finished else [])


async def test_failed_draft_save_stops_before_engine(app: ScreenApp) -> None:
    app.fail_save = True
    async with app.run_test() as pilot:
        app.action_reboot()
        await wait_for(
            pilot,
            lambda: isinstance(app.screen, RebootModal) and "5 working" in app.body(),
        )
        await pilot.press("y")
        assert "Failed to stash prompt draft — staying so no text is lost" in app.body()
        assert app.active_reboot is None
        _reboot_session.run_reboot.assert_not_called()


async def test_order_ignores_cancel_and_blocks_update(
    app: ScreenApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    release = threading.Event()

    def run(ui: RebootUI, **kwargs: Any) -> RebootResult:
        ui.progress(Step(Stage.REBOOTING))
        assert release.wait(5)
        assert not ui.canceled()
        return RebootResult(Outcome.RESTARTED)

    monkeypatch.setattr(_reboot_session, "run_reboot", run)
    restart = Mock()
    monkeypatch.setattr(app, "_restart_tui", restart)
    async with app.run_test() as pilot:
        app.action_reboot()
        await wait_for(
            pilot,
            lambda: isinstance(app.screen, RebootModal) and "5 working" in app.body(),
        )
        await pilot.press("y")
        await wait_for(pilot, lambda: "cannot be canceled" in app.keys())
        callbacks = []
        monkeypatch.setattr(
            app, "set_timer", lambda delay, callback: callbacks.append(callback)
        )
        restart_after_update_when_ready(
            app, "updated", deferred=False, deadline=0.0, notify=Mock()
        )
        restart.assert_not_called()
        await pilot.press("escape", "ctrl+c", "q", "Q")
        assert "cannot be canceled" in app.keys()
        release.set()
        await wait_for(pilot, lambda: "machine restarted" in app.body())
        callbacks[0]()
        restart.assert_called_once_with(restart_axe=True)


async def test_only_offered_choices_reach_the_engine(
    app: ScreenApp, monkeypatch: pytest.MonkeyPatch
) -> None:
    def run(ui: RebootUI, **kwargs: Any) -> RebootResult:
        assert ui.choose(question(Topic.CHURN), ui.canceled) == Choice.RETRY
        assert ui.choose(question(Topic.RISKS), ui.canceled) == Choice.PROCEED
        assert ui.choose(question(Topic.FINISHERS), ui.canceled) == Choice.CANCEL
        return RebootResult(Outcome.CANCELED, "Answers received.")

    monkeypatch.setattr(_reboot_session, "run_reboot", run)
    async with app.run_test() as pilot:
        app.action_reboot()
        await wait_for(pilot, lambda: "5 working" in app.body())
        await pilot.press("y")
        await wait_for(pilot, lambda: "try again" in app.keys())
        await pilot.press("p", "r")
        await wait_for(pilot, lambda: "proceed anyway" in app.keys())
        await pilot.press("r", "p")
        await wait_for(pilot, lambda: "wait longer" in app.keys())
        await pilot.press("c")
        await wait_for(pilot, lambda: "Answers received" in app.body())
