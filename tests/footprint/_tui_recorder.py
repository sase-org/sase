"""The real TUI recorder with captured hits and no Textual app behind it."""

from __future__ import annotations

from functools import cache
from typing import Any

from sase.ace.tui._app_watchers_footprint import FootprintTuiMixin
from sase.ace.tui.artifact_tabs import resolve_artifacts_subtabs
from sase.ace.tui.keymaps.registry import load_keymap_registry
from sase.ace.tui.keymaps.types import KeymapRegistry
from sase.footprint._catalog_gen_shared import load_bundled_config


@cache
def bundled_registry() -> KeymapRegistry:
    """Return the keymap registry the catalog is generated from."""
    return load_keymap_registry(load_bundled_config()["ace"])


class ResolvedSnapshot:
    """Digit lookup over this install's Artifacts panes."""

    def lookup_digit(self, digit: str | int) -> Any:
        for descriptor in resolve_artifacts_subtabs():
            if descriptor.digit_shortcut == str(digit):
                return descriptor
        return None


class TuiRecorder(FootprintTuiMixin):
    """``FootprintTuiMixin`` whose counter writes land in :attr:`hits`."""

    def __init__(self, registry: KeymapRegistry | None = None) -> None:
        self._keymap_registry = registry or bundled_registry()
        self.current_tab = "agents"
        self.hits: list[tuple[str, str]] = []

    @property
    def app(self) -> TuiRecorder:
        """Stand in for the running app, as Textual nodes expose it."""
        return self

    def _footprint_bump(self, feature_id: str, via: str) -> None:
        self.hits.append((feature_id, via))

    def _artifacts_snapshot(self) -> ResolvedSnapshot:
        return ResolvedSnapshot()

    def take(self) -> list[str]:
        """Return and clear the feature IDs recorded since the last call."""
        recorded = [feature_id for feature_id, _ in self.hits]
        self.hits.clear()
        return recorded
