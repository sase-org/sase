"""Widget tree and inline range editor for the Admin Center Statistics pane."""

from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.events import Resize
from textual.widgets import Input, Static

from sase.stats.registry import (
    STATISTICS_VIEW_BY_ID,
    StatisticsView,
    StatisticsViewSpec,
    statistics_view_description_text,
    statistics_view_supports_grouping,
)
from .statistics_pane_rendering import StatisticsPanePresentationBase

_ACCENT = "#FF87D7"
OVERVIEW_TILE_TARGETS: tuple[tuple[str, StatisticsView], ...] = (
    ("Agents Run", "projects"),
    ("Success Rate", "projects"),
    ("Run commits (this machine)", "projects"),
    ("Plans Proposed", "plans_questions"),
    ("Questions", "plans_questions"),
)


class _StatisticsDescription(Static):
    """One-row, width-aware caption for the active Statistics view."""

    can_focus = False

    def __init__(self, spec: StatisticsViewSpec, **kwargs: Any) -> None:
        self._spec = spec
        self._variant = "full"
        super().__init__(
            statistics_view_description_text(spec, width=0),
            markup=False,
            **kwargs,
        )
        self.styles.width = "100%"

    def set_spec(self, spec: StatisticsViewSpec) -> None:
        """Swap the active view copy and repaint when the caption changes."""
        changed = spec != self._spec
        self._spec = spec
        self._apply_width(int(self.size.width), force=changed)

    def on_resize(self, event: Resize) -> None:
        """Repaint only when the full/compact variant actually changes."""
        self._apply_width(int(event.size.width), force=False)

    def _apply_width(self, width: int, *, force: bool) -> None:
        text = statistics_view_description_text(self._spec, width=width)
        variant = "full" if text.plain == f"› {self._spec.description}" else "compact"
        if not force and variant == self._variant:
            return
        self._variant = variant
        self.update(text)


class _StatTile(Static):
    """Fixed-geometry summary tile. Overview assigns a click-through tooltip."""

    can_focus = False


class _CustomRangeInput(Input):
    """Transient inline range editor owned by the Statistics pane."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def action_cancel(self) -> None:
        pane = self._pane()
        if pane is not None:
            pane._close_custom_range()

    def _pane(self) -> StatisticsPaneLayoutMixin | None:
        node: object | None = self.parent
        while node is not None:
            if isinstance(node, StatisticsPaneLayoutMixin):
                return node
            node = getattr(node, "parent", None)
        return None


class _StatisticsBody(Static):
    """Static body that re-syncs width-sensitive views when scrollbars resize it."""

    def on_resize(self, _event: Resize) -> None:
        for ancestor in self.ancestors:
            repaint = getattr(ancestor, "_repaint_usage_after_layout", None)
            if callable(repaint):
                repaint()
                break


class StatisticsPaneLayoutMixin(StatisticsPanePresentationBase):
    """Compose the Statistics widget tree and own its inline range editor."""

    def compose(self) -> ComposeResult:
        with Horizontal(id="statistics-heading"):
            yield Static(self._brand_text(), id="statistics-brand", markup=False)
            yield Static(
                self._view_trigger_text(),
                id="statistics-view-trigger",
                markup=False,
            )
            with Horizontal(id="statistics-view-pager"):
                yield Static("◀", id="statistics-view-prev", markup=False)
                yield Static(
                    self._view_position_text(),
                    id="statistics-view-count",
                    markup=False,
                )
                yield Static("▶", id="statistics-view-next", markup=False)
            yield Static(self._status_text(), id="statistics-status", markup=False)
        yield _StatisticsDescription(
            STATISTICS_VIEW_BY_ID[self._view],
            id="statistics-description",
        )
        with Horizontal(id="statistics-scope"):
            yield Static(
                self._range_scope_text(),
                id="statistics-scope-range",
                classes="statistics-scope-part",
                markup=False,
            )
            yield Static(
                self._group_scope_text(),
                id="statistics-scope-group",
                classes=(
                    "statistics-scope-part"
                    if statistics_view_supports_grouping(self._view)
                    else "statistics-scope-part hidden"
                ),
                markup=False,
            )
            yield Static(
                self._actor_scope_text(),
                id="statistics-scope-actor",
                classes=(
                    "statistics-scope-part"
                    if self._view == "footprint"
                    else "statistics-scope-part hidden"
                ),
                markup=False,
            )
            yield Static(
                self._project_scope_text(),
                id="statistics-scope-project",
                classes="statistics-scope-part",
                markup=False,
            )
            yield Static(
                self._macro_scope_text(),
                id="statistics-scope-macro",
                classes=(
                    "statistics-scope-part"
                    if self._view == "macros"
                    else "statistics-scope-part hidden"
                ),
                markup=False,
            )
        yield _CustomRangeInput(
            placeholder=(
                "Custom range: yesterday, 12h, 7d, 2w, YYYY-MM, "
                "YYYY-MM-DD..YYYY-MM-DD, or YYYY-MM-DD.."
            ),
            id="statistics-custom-range",
        )
        with Horizontal(id="statistics-tiles"):
            for index, (_caption, _target_view) in enumerate(OVERVIEW_TILE_TARGETS):
                yield _StatTile(
                    self._loading_panel("Loading", height=6),
                    id=f"statistics-tile-{index}",
                    classes="statistics-tile",
                )
        with VerticalScroll(id="statistics-body-scroll"):
            yield _StatisticsBody(
                self._loading_panel("Loading statistics", height=8),
                id="statistics-body",
            )
        yield Static(self._hints_text(), id="statistics-hints", markup=False)

    def _update_heading(self) -> None:
        super()._update_heading()
        self._update_rail()

    def _update_rail(self) -> None:
        """Keep the description rail on the mounted ``_view`` catalog row."""
        try:
            self.query_one(
                "#statistics-description",
                _StatisticsDescription,
            ).set_spec(STATISTICS_VIEW_BY_ID[self._view])
        except Exception:
            pass

    def _close_custom_range(self) -> None:
        try:
            self.query_one("#statistics-custom-range", Input).display = False
        except Exception:
            pass
        try:
            self.screen.set_focus(self)  # type: ignore[attr-defined]
        except Exception:
            self.focus()


__all__ = ["OVERVIEW_TILE_TARGETS", "StatisticsPaneLayoutMixin"]
