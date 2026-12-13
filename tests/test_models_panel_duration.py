"""Models panel duration formatting and picker tests."""

from unittest.mock import MagicMock

from textual.app import App, ComposeResult
from textual.widgets import Input, Label

from sase.ace.tui.modals.models_panel import (
    _DurationPickerModal,
    _format_duration_chosen,
    _format_remaining,
)
from sase.ace.tui.modals.models_panel_duration import (
    OPEN_OVERRIDE_UNTIL,
    OVERRIDE_UNTIL_CLEARED,
    RelativeOverrideDuration,
    _parse_override_custom,
)


def test_format_remaining_hours_minutes() -> None:
    assert _format_remaining(3600 + 30 * 60) == "1h30m"


def test_format_remaining_seconds_when_subminute() -> None:
    assert _format_remaining(45) == "45s"


def test_format_remaining_clamps_negative() -> None:
    assert _format_remaining(-10) == "0s"


def test_format_duration_chosen_until_cleared() -> None:
    assert _format_duration_chosen(None) == "until cleared"


def test_format_duration_chosen_finite() -> None:
    assert _format_duration_chosen(90 * 60.0) == "1h30m"


def test_format_remaining_days() -> None:
    assert _format_remaining(190_260) == "2d4h51m"
    assert _format_remaining(86_400) == "1d"


def _make_duration_modal() -> _DurationPickerModal:
    modal = _DurationPickerModal()
    modal.dismiss = MagicMock()  # type: ignore[method-assign,assignment]
    return modal


def test_duration_preset_1_returns_15m() -> None:
    modal = _make_duration_modal()
    modal.action_preset_1()
    modal.dismiss.assert_called_once_with(RelativeOverrideDuration(15 * 60.0))


def test_duration_preset_3_returns_1h() -> None:
    modal = _make_duration_modal()
    modal.action_preset_3()
    modal.dismiss.assert_called_once_with(RelativeOverrideDuration(60 * 60.0))


def test_duration_preset_6_until_cleared_returns_none() -> None:
    modal = _make_duration_modal()
    modal.action_preset_6()
    modal.dismiss.assert_called_once_with(OVERRIDE_UNTIL_CLEARED)


def test_duration_t_opens_specific_time_path() -> None:
    modal = _make_duration_modal()
    modal.action_choose("t")
    modal.dismiss.assert_called_once_with(OPEN_OVERRIDE_UNTIL)


def test_parse_override_custom_accepts_days() -> None:
    assert _parse_override_custom("30d") == RelativeOverrideDuration(30 * 86400.0)
    assert _parse_override_custom("1d12h") == RelativeOverrideDuration(129600.0)


def test_parse_override_custom_rejects_with_hint() -> None:
    import pytest

    with pytest.raises(
        ValueError, match=r"Invalid duration - try '30m', '2h', '1d12h'\."
    ):
        _parse_override_custom("bogus")


class _DurationPickerTestApp(App[object]):
    """Minimal app for duration picker pilot tests."""

    ENABLE_COMMAND_PALETTE = False

    def compose(self) -> ComposeResult:
        yield from ()


async def test_duration_custom_30d_replays_recording() -> None:
    """Press c, type 30d, press Enter, and get a 30-day override."""
    result: object = None

    async with _DurationPickerTestApp().run_test() as pilot:

        def on_dismiss(value: object) -> None:
            nonlocal result
            result = value

        modal = _DurationPickerModal()
        pilot.app.push_screen(modal, callback=on_dismiss)
        await pilot.pause()

        await pilot.press("c")
        await pilot.pause()

        custom_input = modal.query_one("#override-duration-custom-input", Input)
        custom_input.value = "30d"
        await pilot.pause()

        await pilot.press("enter")
        await pilot.pause()

    assert result == RelativeOverrideDuration(30 * 86400.0)


async def test_duration_custom_bad_text_shows_hint_and_stays_open() -> None:
    """Bad custom text shows the hint error and keeps the modal open."""
    dismissed: list[object] = []

    async with _DurationPickerTestApp().run_test() as pilot:

        def on_dismiss(value: object) -> None:
            dismissed.append(value)

        modal = _DurationPickerModal()
        pilot.app.push_screen(modal, callback=on_dismiss)
        await pilot.pause()

        await pilot.press("c")
        await pilot.pause()

        custom_input = modal.query_one("#override-duration-custom-input", Input)
        custom_input.value = "bogus"
        await pilot.pause()

        await pilot.press("enter")
        await pilot.pause()

        error = modal.query_one("#override-duration-custom-error", Label)
        assert not error.has_class("hidden")
        assert "Invalid duration - try '30m', '2h', '1d12h'." in str(error.content)
        assert modal.query_one("#override-duration-custom-input", Input).has_focus

    assert dismissed == []
