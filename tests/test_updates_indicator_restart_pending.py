"""Pending-restart gear, tooltip, and click tests for the UpdatesAvailableIndicator."""

from __future__ import annotations

from sase.ace.tui.widgets.updates_indicator import UpdatesAvailableIndicator
from tests._updates_indicator_helpers import make_pending_restart, make_running_update


def test_gear_precedence_green_over_yellow() -> None:
    from sase.ace.tui.update_gear import resolve_update_gear

    assert (
        resolve_update_gear(updating=True, restart_pending=True, failed=False)
        == "updating"
    )
    assert (
        resolve_update_gear(updating=False, restart_pending=True, failed=False)
        == "restart_pending"
    )
    assert resolve_update_gear(updating=False, restart_pending=False, failed=True) == (
        "failed"
    )
    assert (
        resolve_update_gear(updating=False, restart_pending=False, failed=False) is None
    )


def test_pending_only_badge_renders_gear_with_zero_counts() -> None:
    indicator = UpdatesAvailableIndicator()
    indicator.set_restart_pending(make_pending_restart())  # type: ignore[arg-type]

    assert indicator.gear_state == "restart_pending"
    assert indicator._body.plain == " ⚙ "
    assert indicator.group_visible is True
    assert UpdatesAvailableIndicator._build_content(
        0, gear="restart_pending"
    ).plain == (" ⚙ ")


def test_pending_badge_holds_single_gear_under_precedence() -> None:
    indicator = UpdatesAvailableIndicator()
    indicator.set_available(2)
    indicator.set_running((make_running_update(),))
    indicator.set_restart_pending(make_pending_restart())  # type: ignore[arg-type]

    assert indicator.gear_state == "updating"
    assert indicator._body.plain.count("⚙") == 1

    indicator.set_running(())

    assert indicator.gear_state == "restart_pending"
    assert indicator._body.plain.count("⚙") == 1


def test_yellow_tooltip_lists_blockers_with_more_and_time() -> None:
    from sase.ace.tui.update_gear import PendingUpdateRestart

    pending = PendingUpdateRestart(
        blocker_labels=("sync", "mail", "a", "b"),
        blocker_identities=("1", "2", "3", "4"),
        queued_at=1700000000.0,
        restart_by=1700000060.0,
    )
    tooltip = UpdatesAvailableIndicator._build_tooltip(0, pending_restart=pending)

    assert "New SASE code installed" in tooltip
    assert "sync, mail, a +1 more" in tooltip
    assert "4 tasks finish" in tooltip
    assert "Click to see what it is waiting on." in tooltip
    assert ":" in tooltip


def test_yellow_tooltip_uses_wait_phrase_when_set() -> None:
    from sase.ace.tui.update_gear import PendingUpdateRestart

    pending = PendingUpdateRestart(
        blocker_labels=("plugin install sample",),
        blocker_identities=("plugin-install-1",),
        queued_at=1700000000.0,
        restart_by=1700000060.0,
        wait_phrase="1 installation change finishes",
    )
    tooltip = UpdatesAvailableIndicator._build_tooltip(0, pending_restart=pending)

    assert "once 1 installation change finishes: plugin install sample" in tooltip
    assert "tasks finish" not in tooltip


def test_set_restart_pending_noops_on_equal_value() -> None:
    indicator = UpdatesAvailableIndicator()
    indicator.set_restart_pending(make_pending_restart())  # type: ignore[arg-type]
    body_before = indicator._body.plain
    tooltip_before = indicator.tooltip

    indicator.set_restart_pending(make_pending_restart())  # type: ignore[arg-type]

    assert indicator._body.plain == body_before
    assert indicator.tooltip == tooltip_before


async def test_click_while_pending_dispatches_open_restart_blockers() -> None:
    from textual.app import App, ComposeResult

    calls: list[str] = []

    class _TestApp(App[None]):
        def compose(self) -> ComposeResult:
            yield UpdatesAvailableIndicator(id="updates-indicator")

        def action_open_updates_panel(self) -> None:
            calls.append("updates")

        def action_open_update_procs(self) -> None:
            calls.append("procs")

        def action_open_restart_blockers(self) -> None:
            calls.append("blockers")

    app = _TestApp()
    async with app.run_test() as pilot:
        indicator = pilot.app.query_one(
            "#updates-indicator",
            UpdatesAvailableIndicator,
        )
        indicator.set_restart_pending(make_pending_restart())  # type: ignore[arg-type]
        await pilot.click("#updates-indicator")
        await pilot.pause()
        assert calls == ["blockers"]
