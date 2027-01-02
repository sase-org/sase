"""The wait modal's urgency field: pick how soon an agent should start.

The levels come from this machine's configuration, which a worker reads. Without any
the field stays hidden.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from rich.text import Text
from textual.containers import Container
from textual.css.query import NoMatches
from textual.screen import ModalScreen
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option
from textual.worker import Worker

from .wait_modal_types import WaitModalResult
from .wait_modal_widgets import WaitInput

#: The list wraps a longer row, which would hide other levels.
_DESCRIPTION_WIDTH = 38


@dataclass(frozen=True)
class WaitUrgencyLevel:
    """One level, with the numbers that it gives the edited agent now.

    ``covers_turn`` is false when the level would be for the session's worker turns
    and not for the turn that waits or runs now.
    """

    level: int
    description: str
    limit: float | None = None
    priority: int | None = None
    covers_turn: bool = True

    @property
    def numbers(self) -> str:
        """Return ``28 units · p8``, without what is not known."""
        from sase.ace.tui.models.agent_runner_slots import format_capacity_value

        parts = []
        if self.limit is not None:
            amount = format_capacity_value(self.limit, minimum_decimal=False)
            parts.append(f"{amount} unit{'' if amount == '1' else 's'}")
        if self.priority is not None:
            parts.append(f"p{self.priority}")
        return " · ".join(parts)


@dataclass(frozen=True)
class WaitUrgencyLevels:
    """This machine's levels, and the profile that set their numbers."""

    levels: tuple[WaitUrgencyLevel, ...] = ()
    profile: str | None = None

    def find(self, level: int | None) -> WaitUrgencyLevel | None:
        return next((item for item in self.levels if item.level == level), None)


@dataclass(frozen=True)
class _UrgencyValidation:
    valid: bool
    level: int | None
    message: str
    css_class: str


def _validate_urgency_token(
    token: str, levels: WaitUrgencyLevels
) -> _UrgencyValidation:
    """Validate an urgency level for live preview."""
    token = token.strip().lower().removeprefix("u")
    if not token:
        return _UrgencyValidation(
            True, None, "no level of its own", "wait-time-neutral"
        )
    found = levels.find(int(token)) if token.isdecimal() else None
    if found is None:
        known = ", ".join(str(item.level) for item in levels.levels)
        return _UrgencyValidation(
            False, None, f"not a level here; pick one of {known}", "wait-time-error"
        )
    message = found.description.rstrip(".")
    if found.numbers:
        message += f": {found.numbers}"
    if levels.profile is not None:
        from sase.core.runner_slots.urgency import profile_label

        message += f" in {profile_label(levels.profile)}"
    if not found.covers_turn:
        message += ", for its worker turns"
    return _UrgencyValidation(True, found.level, message, "wait-time-valid")


def _urgency_option(level: WaitUrgencyLevel) -> Option:
    """Render one level as a completion row."""
    text = Text(no_wrap=True, overflow="ellipsis")
    text.append("U", style="dim")
    text.append(f"{level.level:<3}", style="bold #87AFD7")
    text.append(f"{level.numbers:<17}", style="dim")
    description = Text(level.description)
    description.truncate(_DESCRIPTION_WIDTH, overflow="ellipsis")
    text.append_text(description)
    return Option(text, id=f"wait-urgency-{level.level}")


class WaitModalUrgencyScreen(ModalScreen[WaitModalResult | None]):
    """Base screen with the state and the behavior of the urgency field."""

    def _init_urgency(
        self,
        current_level: int | None,
        loader: Callable[[], WaitUrgencyLevels] | None,
    ) -> None:
        self._current_urgency = current_level
        self._urgency_loader = loader
        self._urgency_levels = WaitUrgencyLevels()
        self._urgency_worker: Worker[WaitUrgencyLevels] | None = None
        # The level that the field named last, to notice when another is picked.
        self._seen_urgency = current_level

    @property
    def _has_urgency(self) -> bool:
        return bool(self._urgency_levels.levels)

    def _start_urgency_worker(self) -> None:
        if self._urgency_loader is not None:
            self._urgency_worker = self.run_worker(
                self._load_urgency_levels, thread=True, group="wait-urgency"
            )

    def _load_urgency_levels(self) -> WaitUrgencyLevels:
        """Load the levels off the event loop."""
        assert self._urgency_loader is not None
        try:
            return self._urgency_loader()
        except Exception:  # noqa: BLE001 - the field stays hidden without levels.
            return WaitUrgencyLevels()

    def _install_urgency_levels(self, levels: WaitUrgencyLevels | None) -> None:
        """Show the field once it has levels to offer."""
        if levels is None or not levels.levels:
            return
        self._urgency_levels = levels
        try:
            section = self.query_one("#urgency-section", Container)
        except NoMatches:
            return
        option_list = self.query_one("#urgency-completion", OptionList)
        option_list.clear_options()
        option_list.add_options([_urgency_option(item) for item in levels.levels])
        section.display = True
        self._sync_urgency_highlight()
        self._update_urgency_preview()
        # An empty field now says what it takes from the level.
        self._update_capacity_preview()
        self._update_priority_preview()

    def _urgency_token(self) -> str:
        return self.query_one("#urgency-input", WaitInput).value

    def _sync_urgency_highlight(self) -> None:
        level = _validate_urgency_token(
            self._urgency_token(), self._urgency_levels
        ).level
        option_list = self.query_one("#urgency-completion", OptionList)
        option_list.highlighted = next(
            (
                index
                for index, item in enumerate(self._urgency_levels.levels)
                if item.level == level
            ),
            0 if self._urgency_levels.levels else None,
        )

    def _urgency_changed(self) -> None:
        """Follow the field. Another level clears a typed limit and priority."""
        if not self._has_urgency:
            return
        level = self._update_urgency_preview().level
        if level == self._seen_urgency:
            return
        self._seen_urgency = level
        if level is not None:
            self._sync_urgency_highlight()
            self.query_one("#capacity-input", WaitInput).value = ""
            self.query_one("#priority-input", WaitInput).value = ""
        self._update_capacity_preview()
        self._update_priority_preview()

    def _accept_urgency_index(self, index: int | None) -> bool:
        """Put the level of one completion row in the field."""
        levels = self._urgency_levels.levels
        if index is None or not 0 <= index < len(levels):
            return False
        field = self.query_one("#urgency-input", WaitInput)
        field.value = str(levels[index].level)
        field.cursor_position = len(field.value)
        field.focus()
        return True

    def _accept_highlighted_urgency(self) -> bool:
        option_list = self.query_one("#urgency-completion", OptionList)
        return self._accept_urgency_index(option_list.highlighted)

    def _urgency_validation(self) -> _UrgencyValidation:
        if not self._has_urgency:
            # Nothing can be picked, so the agent keeps what it has.
            return _UrgencyValidation(
                True, self._current_urgency, "", "wait-time-neutral"
            )
        return _validate_urgency_token(self._urgency_token(), self._urgency_levels)

    def _update_urgency_preview(self) -> _UrgencyValidation:
        """Update the preview and return the current validation state."""
        validation = self._urgency_validation()
        self._apply_validation_preview(
            "#urgency-preview", validation.message, validation.css_class
        )
        return validation

    def _level_hint(self, name: str) -> str | None:
        """Return ``from U2: 28 units`` for a field that the level fills in."""
        from sase.ace.tui.models.agent_runner_slots import format_capacity_value

        found = self._urgency_levels.find(self._urgency_validation().level)
        if found is None or not found.covers_turn:
            return None
        if name == "priority":
            value = None if found.priority is None else str(found.priority)
        else:
            value = (
                None
                if found.limit is None
                else format_capacity_value(found.limit, minimum_decimal=False)
                + " units"
            )
        return None if value is None else f"from U{found.level}: {value}"

    def _apply_validation_preview(
        self, preview_id: str, message: str, css_class: str
    ) -> None:
        """Update one preview line; implemented by the concrete modal."""
        self.query_one(preview_id, Static).update(message)

    def _update_capacity_preview(self) -> object:
        """Update the capacity preview; implemented by the concrete modal."""
        raise NotImplementedError

    def _update_priority_preview(self) -> object:
        """Update the priority preview; implemented by the concrete modal."""
        raise NotImplementedError


__all__ = [
    "WaitModalUrgencyScreen",
    "WaitUrgencyLevel",
    "WaitUrgencyLevels",
]
