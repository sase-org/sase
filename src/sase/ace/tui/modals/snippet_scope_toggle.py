"""Focusable Scope toggle shared by gt, gT, and gX snippet surfaces."""

from __future__ import annotations

from rich.text import Text
from textual.binding import Binding
from textual.message import Message
from textual.widgets import Static

from .snippet_scope_ux import (
    SCOPE_GLOBAL,
    SCOPE_GLOBAL_LABEL,
    SCOPE_SASE,
    SCOPE_SASE_LABEL,
    SnippetScope,
    coerce_snippet_scope,
    other_scope,
)


class SnippetScopeToggle(Static, can_focus=True):
    """Two-state Scope control: Global versus SASE only."""

    BINDINGS = [
        Binding("space", "cycle_scope", "Toggle Scope", show=False),
        Binding("left", "set_global", "Global Scope", show=False),
        Binding("right", "set_sase", "SASE Scope", show=False),
    ]

    class Changed(Message):
        """The user or a smart default changed the selected Scope."""

        def __init__(
            self,
            toggle: SnippetScopeToggle,
            scope: SnippetScope,
            *,
            overridden: bool,
        ) -> None:
            super().__init__()
            self.toggle = toggle
            self.scope = scope
            self.overridden = overridden

        @property
        def control(self) -> SnippetScopeToggle:
            return self.toggle

    def __init__(
        self,
        scope: str = SCOPE_GLOBAL,
        *,
        overridden: bool = False,
        accent: str = "#87D7FF",
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(id=id, classes=classes, markup=False)
        self._scope = coerce_snippet_scope(scope)
        self._overridden = overridden
        self._accent = accent
        self._refresh()

    @property
    def scope(self) -> SnippetScope:
        return self._scope

    @property
    def overridden(self) -> bool:
        return self._overridden

    def set_scope(
        self,
        scope: str,
        *,
        overridden: bool | None = None,
        notify: bool = False,
    ) -> None:
        """Update the selected Scope, optionally posting :class:`Changed`."""
        next_scope = coerce_snippet_scope(scope)
        next_overridden = self._overridden if overridden is None else overridden
        if next_scope == self._scope and next_overridden == self._overridden:
            return
        self._scope = next_scope
        self._overridden = next_overridden
        self._refresh()
        if notify:
            self.post_message(
                self.Changed(self, self._scope, overridden=self._overridden)
            )

    def action_cycle_scope(self) -> None:
        self.set_scope(other_scope(self._scope), overridden=True, notify=True)

    def action_set_global(self) -> None:
        self.set_scope(SCOPE_GLOBAL, overridden=True, notify=True)

    def action_set_sase(self) -> None:
        self.set_scope(SCOPE_SASE, overridden=True, notify=True)

    def _refresh(self) -> None:
        text = Text()
        global_style = (
            f"bold reverse {self._accent}" if self._scope == SCOPE_GLOBAL else "dim"
        )
        sase_style = (
            f"bold reverse {self._accent}" if self._scope == SCOPE_SASE else "dim"
        )
        text.append(SCOPE_GLOBAL_LABEL, style=global_style)
        text.append("   ", style="dim")
        text.append(SCOPE_SASE_LABEL, style=sase_style)
        self.update(text)


__all__ = ["SnippetScopeToggle"]
