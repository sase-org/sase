"""Loading, empty, and failure panels for the Statistics pane."""

from __future__ import annotations

from rich.align import Align
from rich.console import Group
from rich.panel import Panel
from rich.text import Text

from sase.stats.loader import StatisticsViewData
from ._statistics_pane_rendering_shared import (
    ACCENT,
    CYAN,
    GOLD,
    StatisticsRenderingSharedMixin,
)


class StatisticsStatePanelsMixin(StatisticsRenderingSharedMixin):
    """Build the panels shown when a Statistics view has no report to paint."""

    def _empty_state_message(self) -> str:
        """Describe what's missing for the currently selected view."""
        if self._view == "activity":
            return "No skill or memory activity recorded"
        if self._view == "plans_questions":
            return "No plans or questions recorded"
        if self._view == "projects":
            return "No projects recorded"
        return "No agent runs recorded"

    def _empty_state_renderable(self, result: StatisticsViewData) -> Panel:
        """Build recovery guidance for a range with no matching data."""
        range_key = self._effective_key("cycle_range")
        recovery = Text()
        recovery.append(f"Press {range_key}", style=f"bold {CYAN}")
        recovery.append(" to widen the range.")
        lines: list[Text] = [
            Text(
                f"{self._empty_state_message()} in "
                f"{result.selected_range.display_label}.",
                style="dim italic",
            ),
            recovery,
        ]
        if result.project_filter is not None:
            project_keys = self._effective_project_keys()
            project_label = result.project_display_snapshot.label_for(
                result.project_filter
            )
            clear_filter = Text()
            clear_filter.append(f"Press {project_keys}", style=f"bold {GOLD}")
            clear_filter.append(f" to clear the {project_label} project filter.")
            lines.append(clear_filter)
        return Panel(
            Align.center(Group(*lines), vertical="middle"),
            title="Statistics",
            border_style="#444444",
            height=max(8, int(self.size.height or 24) - 11),
        )

    def _error_state_renderable(self, message: str) -> Panel:
        """Build first-load failure guidance using the effective refresh key."""
        refresh_key = self._effective_key("refresh")
        retry = Text()
        retry.append(f"Press {refresh_key}", style=f"bold {ACCENT}")
        retry.append(" to retry.")
        return Panel(
            Align.center(
                Group(Text(message, style="red"), retry),
                vertical="middle",
            ),
            title="Statistics unavailable",
            border_style="red",
            height=max(8, int(self.size.height or 24) - 11),
        )

    def _runners_unavailable_renderable(self, result: StatisticsViewData) -> Panel:
        """Build guidance for an absent runner payload without hiding other views."""
        refresh_key = self._effective_key("refresh")
        range_key = self._effective_key("cycle_range")
        retry = Text()
        retry.append(f"Press {refresh_key}", style=f"bold {ACCENT}")
        retry.append(" to retry, or ")
        retry.append(range_key, style=f"bold {CYAN}")
        retry.append(" to choose another range.")
        lines: list[Text] = [
            Text(
                "No runner occupancy snapshot is available for "
                f"{result.selected_range.display_label}.",
                style="dim italic",
            ),
            Text(
                "The response may be older or partial, or All time may have no "
                "valid runner coverage.",
                style="dim",
            ),
            retry,
        ]
        if result.project_filter is not None:
            project_keys = self._effective_project_keys()
            project_label = result.project_display_snapshot.label_for(
                result.project_filter
            )
            clear_filter = Text()
            clear_filter.append(f"Press {project_keys}", style=f"bold {GOLD}")
            clear_filter.append(f" to clear the {project_label} project filter.")
            lines.append(clear_filter)
        return Panel(
            Align.center(Group(*lines), vertical="middle"),
            title="Runners unavailable",
            border_style="#444444",
            height=max(8, int(self.size.height or 24) - 11),
        )

    @staticmethod
    def _loading_panel(
        label: str,
        *,
        width: int = 18,
        height: int = 6,
    ) -> Panel:
        return Panel(
            Align.center(Text(label, style="dim italic"), vertical="middle"),
            border_style="#444444",
            width=width,
            height=height,
            padding=0,
        )


__all__ = ["StatisticsStatePanelsMixin"]
