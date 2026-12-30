"""Verdict, title, and legend summary behavior for plan approval views."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rich.console import RenderableType
from rich.text import Text
from textual.containers import VerticalScroll
from textual.widgets import Static

from ._plan_approval_view_state import PlanApprovalViewState
from .gate_branch_controls import GateBranchControls
from .plan_decision_sheet import verdict_for_selection

if TYPE_CHECKING:
    from sase.sdd.plan_research import PlanResearchEntry
    from sase.tale_followup_routing import TaleFollowupModelRoute
    from .plan_approval_legend import LegendReviewSummary


def _provider_badge_markup(llm_provider: str | None, model: str | None) -> str:
    """Render a Rich-markup badge like ``CLAUDE(opus)`` with provider theming.

    Returns an empty string when neither field is set, so callers can collapse
    the title to its unbadged form.
    """
    from sase.ace.tui.provider_styles import provider_model_badge_markup

    return provider_model_badge_markup(llm_provider, model)


def _short_verdict_label(
    epic: bool, commit_plan: bool, run_coder: bool, *, legend: bool = False
) -> str:
    if legend:
        return "✵ Legend"
    if epic:
        return "Epic"
    if commit_plan and run_coder:
        return "Tale"
    if run_coder:
        return "Coder"
    return "Commit"


class PlanApprovalVerdictMixin(PlanApprovalViewState):
    """Provide plan verdict and title rendering behavior."""

    def _is_legend_review(self) -> bool:
        return getattr(self, "_default_choice", "approve") == "legend"

    def _legend_review_summary(self) -> LegendReviewSummary | None:
        from .plan_approval_legend import build_legend_review_summary

        explicit = getattr(self, "_legend_summary", None)
        if explicit is not None:
            return explicit
        if not self._is_legend_review():
            return None
        cached = getattr(self, "_legend_summary_cache", None)
        if cached is not None:
            return cached
        content = getattr(self, "_plan_content", None)
        plan_file = getattr(self, "_plan_file", None)
        if content is None and isinstance(plan_file, str) and plan_file:
            try:
                content = self._read_plan_file()
            except Exception:
                content = None
        summary = build_legend_review_summary(
            plan_content=content,
            include_autonomy=True,
        )
        self._legend_summary_cache = summary
        return summary

    def _research_entries(self) -> tuple[PlanResearchEntry, ...]:
        from .plan_approval_legend import research_entries_from_content

        cached = getattr(self, "_research_cache", None)
        content = getattr(self, "_plan_content", None)
        if content is None:
            # Path-only modals: reuse the first-paint cache on keypress so
            # toggling Launch coder does not re-read the plan file.
            if isinstance(cached, tuple) and len(cached) == 2:
                return cached[1]
            plan_file = getattr(self, "_plan_file", None)
            if isinstance(plan_file, str) and plan_file:
                try:
                    content = self._read_plan_file()
                except Exception:
                    content = None
            if not isinstance(content, str):
                return ()
        elif isinstance(cached, tuple) and len(cached) == 2 and cached[0] == content:
            return cached[1]
        if not isinstance(content, str):
            return ()
        entries = research_entries_from_content(content)
        self._research_cache = (content, entries)
        return entries

    def _has_research(self) -> bool:
        return bool(self._research_entries())

    def _research_renderable(self) -> RenderableType:
        from .plan_approval_legend import format_plan_research

        return format_plan_research(self._research_entries())

    def _refresh_research(self) -> None:
        try:
            rows = self.query_one("#plan-research", VerticalScroll)  # type: ignore[attr-defined]
            rows.set_class(not self._has_research(), "hidden")
            self.query_one("#plan-research-rows", Static).update(  # type: ignore[attr-defined]
                self._research_renderable()
            )
        except Exception:
            pass

    def _legend_subheader_text(self) -> Text:
        from .plan_approval_legend import format_legend_subheader_text

        summary = self._legend_review_summary()
        if summary is None:
            return Text("")
        return format_legend_subheader_text(summary)

    def _refresh_legend_subheader(self) -> None:
        if not self._is_legend_review():
            return
        try:
            widget = self.query_one("#plan-legend-subheader", Static)  # type: ignore[attr-defined]
            widget.update(self._legend_subheader_text())
        except Exception:
            pass

    def _build_title_markup(self) -> str:
        """Return the Rich markup string used for the modal title."""
        badge = _provider_badge_markup(self._llm_provider, self._model)
        badge_segment = f"  {badge}" if badge else ""
        choice = getattr(self, "_default_choice", "approve")
        if choice == "legend":
            markup = f"[bold #FF8700]✵ Legend Review[/bold #FF8700]{badge_segment}"
        else:
            title = "Epic Review" if choice == "epic" else "Plan Review"
            markup = f"[bold cyan]{title}[/bold cyan]{badge_segment}"
        banner = getattr(self, "_escalation_unavailable", None)
        if isinstance(banner, str) and banner:
            markup += f"\n[bold #FFAF00]{banner}[/bold #FFAF00]"
        return markup

    def _decisions_header(self, sheet: dict[str, Any] | None = None) -> str:
        total = len(self._decision_definitions)
        memos = sum(
            1 for d in self._decision_definitions if d.get("memory") is not None
        )
        changed = 0
        if isinstance(sheet, dict):
            rows = sheet.get("rows")
            if isinstance(rows, list):
                changed = sum(
                    1 for row in rows if isinstance(row, dict) and row.get("changed")
                )
        else:
            try:
                changed = int(
                    self._decision_draft.sheet().get("changed_count", 0)  # type: ignore[attr-defined]
                )
            except Exception:
                changed = 0
        header = f"Decisions · {total}"
        if changed:
            header += f" · {changed} changed"
        if memos:
            header += f" · 🧠 {memos}"
        if self._settled_text:
            header = f"{self._settled_text} · {header}"
        return header

    def _current_verdict(self) -> str:
        if self._is_legend_review():
            from .plan_approval_legend import format_legend_verdict_prefix

            return format_legend_verdict_prefix(self._legend_review_summary())
        epic = self._default_choice == "epic"
        try:
            controls = self.query_one(GateBranchControls)  # type: ignore[attr-defined]
            branch_index = next(
                index
                for index, branch in enumerate(self._gate.branches)
                if "approve" in branch
            )
            selected = set(controls.selected_option_ids(branch_index))
            from sase.plan_gate import PLAN_APPROVE_OPTION_ID, PLAN_COMMIT_OPTION_ID

            commit = PLAN_COMMIT_OPTION_ID in selected
            run = PLAN_APPROVE_OPTION_ID in selected
        except Exception:
            commit = True
            run = True
        return verdict_for_selection(commit_plan=commit, run_coder=run, epic=epic)

    def _enter_badge(self, sheet: dict[str, Any] | None = None) -> Text:
        from .gate_primary_footer import primary_action_badge_for_label

        legend = self._is_legend_review()
        epic = self._default_choice == "epic"
        try:
            controls = self.query_one(GateBranchControls)  # type: ignore[attr-defined]
            branch_index = next(
                index
                for index, branch in enumerate(self._gate.branches)
                if "approve" in branch
            )
            selected = set(controls.selected_option_ids(branch_index))
            from sase.plan_gate import PLAN_APPROVE_OPTION_ID, PLAN_COMMIT_OPTION_ID

            commit = PLAN_COMMIT_OPTION_ID in selected
            run = PLAN_APPROVE_OPTION_ID in selected
        except Exception:
            commit = True
            run = True
        label = _short_verdict_label(epic, commit, run, legend=legend)
        if not self.has_decisions:  # type: ignore[attr-defined]
            return primary_action_badge_for_label(
                label, self._gate_keymaps.submit_primary
            )
        verdict = verdict_for_selection(
            commit_plan=commit, run_coder=run, epic=epic, legend=legend
        )
        short = self._decision_draft.short_summary(verdict, sheet)
        return primary_action_badge_for_label(
            f"{label} · {short}", self._gate_keymaps.submit_primary
        )

    def _tale_coder_route(self) -> TaleFollowupModelRoute | None:
        """Return the cached tale coder route for the reviewed content.

        Computed once from ``validate_plan(content, "tale", mode="launch")`` plus
        :func:`tale_followup_model_route_from_plan` and keyed on the exact
        content string, so keypress paths reuse the cached value without disk
        I/O or re-validation. Returns ``None`` when the document has no valid
        tale frontmatter.
        """
        try:
            content = getattr(self, "_plan_content", None)
            if content is None:
                cached_content = getattr(self, "_tale_coder_route_content", None)
                if cached_content is not None:
                    return getattr(self, "_cached_tale_coder_route", None)
                if hasattr(self, "_cached_tale_coder_route"):
                    return getattr(self, "_cached_tale_coder_route", None)
                try:
                    content = self._read_plan_file()  # type: ignore[attr-defined]
                except Exception:
                    return None
                if not isinstance(content, str):
                    return None
            cached_content = getattr(self, "_tale_coder_route_content", None)
            if cached_content == content:
                return getattr(self, "_cached_tale_coder_route", None)
            try:
                from sase.sdd.plan_validate import validate_plan
                from sase.tale_followup_routing import (
                    tale_followup_model_route_from_plan,
                )

                validation = validate_plan(content, "tale", mode="launch")
                if not validation.ok or validation.plan is None:
                    self._cached_tale_coder_route = None  # type: ignore[attr-defined]
                    self._tale_coder_route_content = content  # type: ignore[attr-defined]
                    return None
                route = tale_followup_model_route_from_plan(validation.plan)
            except Exception:
                try:
                    self._cached_tale_coder_route = None  # type: ignore[attr-defined]
                    self._tale_coder_route_content = content  # type: ignore[attr-defined]
                except Exception:
                    pass
                return None
            try:
                self._cached_tale_coder_route = route  # type: ignore[attr-defined]
                self._tale_coder_route_content = content  # type: ignore[attr-defined]
            except Exception:
                pass
            return route
        except Exception:
            return None

    def _verdict_summary_text(self, sheet: dict[str, Any] | None = None) -> Text:
        verdict = self._current_verdict()
        if not self.has_decisions:  # type: ignore[attr-defined]
            # No decisions: still render the verdict sentence so line 3 exists.
            base = Text(f"→ {verdict}", style="dim")
        else:
            try:
                sentence = self._decision_draft.full_summary(verdict, sheet)
            except Exception:
                sentence = f"→ {verdict}"
            base = Text(sentence, style="dim")
        try:
            if getattr(self, "_default_choice", "tale") in {"epic", "legend"}:
                return base
            try:
                controls = self.query_one(GateBranchControls)  # type: ignore[attr-defined]
                branch_index = next(
                    index
                    for index, branch in enumerate(self._gate.branches)
                    if "approve" in branch
                )
                selected = set(controls.selected_option_ids(branch_index))
                from sase.plan_gate import PLAN_APPROVE_OPTION_ID

                run = PLAN_APPROVE_OPTION_ID in selected
            except Exception:
                run = True
            if not run:
                return base
            route = self._tale_coder_route()
            if route is None:
                return base
            from sase.sdd.plan_display import PLAN_PHASE_MODEL_STYLE

            base.append(" · model ", style="dim")
            style = PLAN_PHASE_MODEL_STYLE if route.explicit_model else "dim"
            base.append(route.directive, style=style)
            return base
        except Exception:
            return base
