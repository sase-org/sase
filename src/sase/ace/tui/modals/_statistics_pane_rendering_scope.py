"""Scope row for the Statistics pane: range, group, actor, project, and macro."""

from __future__ import annotations

from typing import TYPE_CHECKING

from rich.text import Text
from textual.widgets import Static

from sase.ace.tui.provider_styles import provider_emoji_badge, provider_name_style
from sase.project_accents import project_accent
from sase.stats.registry import (
    ProjectsGroupBy,
    statistics_group_label,
    statistics_view_supports_grouping,
)
from sase.telemetry.render import categorical_color
from ._statistics_pane_rendering_shared import (
    ACCENT,
    CYAN,
    GOLD,
    StatisticsRenderingSharedMixin,
)

_GREEN = "#5FD75F"


class StatisticsScopeRenderingMixin(StatisticsRenderingSharedMixin):
    """Paint the active filters and the keys that change them."""

    if TYPE_CHECKING:

        def _effective_projects_group_by(self) -> ProjectsGroupBy: ...

    @staticmethod
    def _scope_text(key: str, label: str, *, accent: str) -> Text:
        scope = Text(no_wrap=True, overflow="ellipsis")
        scope.append(f" {key} ", style=f"bold reverse {accent}")
        scope.append(f" {label} ", style="bold")
        return scope

    def _range_scope_text(self) -> Text:
        key = self._join_bound_keys("cycle_range", "cycle_range_reverse", sep="/")
        scope = self._scope_text(key, "Range", accent=CYAN)
        if self._preset_key is None:
            scope.append("Custom", style=f"bold {CYAN}")
            scope.append(" · ", style="dim")
        scope.append(self._range.display_label, style=f"bold {CYAN}")
        if not self._compact_scope:
            scope.append(" · ", style="dim")
            scope.append(self._range.label, style=CYAN)
        return scope

    def _group_scope_text(self) -> Text:
        key = self._effective_key("cycle_group")
        scope = self._scope_text(key, "Group", accent=_GREEN)
        if self._view == "projects":
            scope.append(
                "Projects · "
                f"{statistics_group_label('projects', self._effective_projects_group_by())}",
                style=f"bold {_GREEN}",
            )
        elif self._view == "macros":
            scope.append(
                f"Macros · {statistics_group_label('macros', self._macros_group_by)}",
                style=f"bold {_GREEN}",
            )
        elif self._view == "perf":
            scope.append(
                f"Perf · {statistics_group_label('perf', self._perf_group_by)}",
                style=f"bold {_GREEN}",
            )
        elif self._view == "footprint":
            scope.append(
                "Footprint · "
                f"{statistics_group_label('footprint', self._footprint_lens)}",
                style=f"bold {_GREEN}",
            )
        elif self._view == "usage":
            if self._usage_drilldown_provider is not None:
                drill_key = self._effective_key("drill_up")
                drill_scope = self._scope_text(drill_key, "Provider", accent=_GREEN)
                badge = provider_emoji_badge(self._usage_drilldown_provider)
                if badge:
                    drill_scope.append(f"{badge} ")
                drill_scope.append(
                    self._usage_drilldown_provider,
                    style=provider_name_style(self._usage_drilldown_provider),
                )
                return drill_scope
            scope.append(
                f"Usage · {statistics_group_label('usage', self._usage_group_by)}",
                style=f"bold {_GREEN}",
            )
        else:
            scope.append("—", style="dim")
        return scope

    def _actor_scope_text(self) -> Text:
        scope = self._scope_text(
            self._effective_key("cycle_actor"), "Actor", accent=GOLD
        )
        scope.append(self._footprint_actor.title(), style=f"bold {GOLD}")
        return scope

    def _project_scope_text(self) -> Text:
        key = self._effective_project_keys()
        scope = self._scope_text(key, "Project", accent=GOLD)
        not_applied = self._view in {"perf", "usage"}
        if self._project_filter is None:
            project_label = "All projects"
            label_style = "dim" if not_applied else f"bold {GOLD}"
            scope.append(project_label, style=label_style)
        else:
            project_label = self._project_filter
            if self._last_result is not None:
                project_label = self._last_result.project_display_snapshot.label_for(
                    self._project_filter
                )
            if not_applied:
                scope.append(project_label, style="dim")
            else:
                scope.append(
                    "■ ",
                    style=project_accent(
                        self._project_filter,
                        among=(self._project_filter,),
                    ),
                )
                scope.append(project_label, style=f"bold {GOLD}")
        if not_applied:
            scope.append(" · not applied", style="dim")
        return scope

    def _macro_scope_text(self) -> Text:
        scope = self._scope_text(
            self._effective_macro_keys(),
            "Macro",
            accent=ACCENT,
        )
        if self._macro_focus is None:
            scope.append("All macros", style=f"bold {ACCENT}")
        else:
            scope.append("■ ", style=categorical_color(self._macro_focus))
            scope.append(f"#{self._macro_focus}", style=f"bold {ACCENT}")
        return scope

    def _effective_macro_keys(self) -> str:
        """Combine the configured focus and clear-focus keys."""
        return self._join_bound_keys("focus_macro", "clear_macro_focus", sep="/")

    def _update_scope(self) -> None:
        self._update_static("#statistics-scope-range", self._range_scope_text())
        try:
            group_scope = self.query_one("#statistics-scope-group", Static)
            group_scope.set_class(
                not statistics_view_supports_grouping(self._view),
                "hidden",
            )
            group_scope.update(self._group_scope_text())
        except Exception:
            pass
        try:
            actor_scope = self.query_one("#statistics-scope-actor", Static)
            actor_scope.set_class(self._view != "footprint", "hidden")
            actor_scope.update(self._actor_scope_text())
        except Exception:
            pass
        try:
            project_scope = self.query_one("#statistics-scope-project", Static)
            project_scope.set_class(self._view == "footprint", "hidden")
        except Exception:
            pass
        self._update_static("#statistics-scope-project", self._project_scope_text())
        try:
            macro_scope = self.query_one("#statistics-scope-macro", Static)
            macro_scope.set_class(self._view != "macros", "hidden")
            macro_scope.update(self._macro_scope_text())
        except Exception:
            pass


__all__ = ["StatisticsScopeRenderingMixin"]
