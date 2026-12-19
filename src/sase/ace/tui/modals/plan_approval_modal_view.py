"""Layout, verdict display, and document-pane behavior for the plan modal.

This mixin owns everything
:class:`~sase.ace.tui.modals.plan_approval_modal.PlanApprovalModal` shows: the
title badge, the verdict summary, ``compose`` itself, the footer hint line, and
scrolling the review document. Submission, focus movement, and clipboard
actions live in
:mod:`~sase.ace.tui.modals.plan_approval_modal_controls`.
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sase.tale_followup_routing import TaleFollowupModelRoute

    from .plan_approval_legend import LegendReviewSummary

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Container, Vertical, VerticalScroll
from textual.widgets import Static

from sase._plan_gate_shared import PLAN_EDIT_OPERATION_ID

from ..keymaps import GateModalKeymaps
from ..util.frontmatter_syntax import markdown_document_syntax, tinted_document_text
from .gate_branch_controls import GateBranchControls, GateBranchData
from .plan_approval_footer import plan_approval_footer_text
from .plan_approval_gate_data import HOST_COLLECTED_PROPERTIES
from .plan_approval_results import PlanApprovalChoice
from .plan_decision_document import (
    cache_callout_spans,
    fold_plan_decisions_content,
    scroll_target_for_decision,
)
from .plan_decision_rows import PlanDecisionRows
from .plan_decision_sheet import PlanDecisionDraft, verdict_for_selection

__all__ = ["PlanApprovalViewMixin"]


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


class PlanApprovalViewMixin:
    """Render the plan review modal and its verdict displays."""

    _gate: GateBranchData
    _llm_provider: str | None
    _model: str | None
    _default_choice: PlanApprovalChoice
    _plan_file: str
    _plan_content: str | None
    _settled_text: str | None
    _escalation_unavailable: str | None
    _gate_keymaps: GateModalKeymaps
    _decision_definitions: list[dict[str, Any]]
    _decision_draft: PlanDecisionDraft
    _fold_map: dict[int, int]
    _callout_spans: list[dict[str, Any]]
    _cached_enter_badge: Text | None
    _legend_summary: LegendReviewSummary | None
    _legend_summary_cache: LegendReviewSummary | None
    _research_refs_cache: tuple[str, tuple[str, ...]] | None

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

    def _research_refs(self) -> tuple[str, ...]:
        from .plan_approval_legend import extract_research_refs_from_content

        summary = getattr(self, "_legend_summary", None) or getattr(
            self, "_legend_summary_cache", None
        )
        if summary is not None and summary.research_refs:
            return tuple(summary.research_refs)
        cached = getattr(self, "_research_refs_cache", None)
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
        refs = extract_research_refs_from_content(content)
        self._research_refs_cache = (content, refs)
        return refs

    def _has_research(self) -> bool:
        return bool(self._research_refs())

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

    def _ensure_fold_cache(self, content: str) -> str:
        """Fold *content* only when it changed since the last fold."""
        last = getattr(self, "_last_fold_content", None)
        if last == content:
            return getattr(self, "_folded_text", content)
        folded, fold_map, _line, _count = fold_plan_decisions_content(content)
        self._fold_map = fold_map
        self._folded_text = folded if fold_map else content  # type: ignore[attr-defined]
        self._last_fold_content = content  # type: ignore[attr-defined]
        return self._folded_text

    def _ensure_callout_spans(self, content: str) -> None:
        """Cache callout spans once per content, including the first paint."""
        last = getattr(self, "_callout_spans_content", None)
        spans = getattr(self, "_callout_spans", None) or []
        if spans and last == content:
            return
        choice = getattr(self, "_default_choice", "tale")
        tier = choice if choice in {"epic", "legend"} else "tale"
        try:
            self._callout_spans = cache_callout_spans(content, tier)  # type: ignore[attr-defined]
        except Exception:
            self._callout_spans = []  # type: ignore[attr-defined]
        try:
            self._callout_spans_content = content  # type: ignore[attr-defined]
        except Exception:
            pass

    def _display_content(self) -> str:
        content = (
            self._plan_content
            if self._plan_content is not None
            else self._read_plan_file()
        )
        return self._ensure_fold_cache(content)

    def _document_renderable(self, folded: str):  # type: ignore[no-untyped-def]
        """Tint the folded document from cached spans + draft values."""
        try:
            values = self._decision_draft.values()  # type: ignore[attr-defined]
        except Exception:
            values = {}
        if getattr(self, "_callout_spans", None):
            try:
                return tinted_document_text(
                    folded,
                    list(self._callout_spans or []),
                    dict(values),
                    dict(getattr(self, "_fold_map", {}) or {}),
                )
            except Exception:
                pass
        return markdown_document_syntax(folded)

    def _refresh_verdict_summary(
        self,
        sheet: dict[str, Any] | None = None,
        card_indexes: list[int] | None = None,
    ) -> None:
        """Refresh summary, footer, header, and cards from one sheet.

        The sheet is computed once per keypress by the caller (or here when
        no caller has one) and shared by every consumer, so ``h``/``l``/Space
        never recompute it. ``card_indexes`` selects the cards to re-render;
        ``None`` re-renders every card.
        """
        if not self.is_mounted:  # type: ignore[attr-defined]
            return
        if sheet is None and self.has_decisions:  # type: ignore[attr-defined]
            try:
                sheet = self._decision_draft.sheet()
            except Exception:
                sheet = None
        try:
            summary = self.query_one("#plan-verdict-summary", Static)  # type: ignore[attr-defined]
            summary.update(self._verdict_summary_text(sheet))
        except Exception:
            pass
        try:
            footer = self.query_one("#plan-approval-footer", Static)  # type: ignore[attr-defined]
            footer.update(self._footer_text(sheet))
        except Exception:
            pass
        if self.has_decisions:  # type: ignore[attr-defined]
            try:
                header = self.query_one("#plan-decisions-header", Static)  # type: ignore[attr-defined]
                header.update(self._decisions_header(sheet))
            except Exception:
                pass
            try:
                rows = self.query_one("#plan-decision-rows", PlanDecisionRows)  # type: ignore[attr-defined]
                rows.set_read_only(self._settled_text is not None)
                sheet_rows: list[dict[str, Any]] = []
                if isinstance(sheet, dict):
                    raw = sheet.get("rows", [])
                    sheet_rows = [r for r in raw if isinstance(r, dict)]
                if card_indexes is None:
                    rows.update_rows(sheet_rows)
                else:
                    rows.refresh_with_sheet(sheet_rows, card_indexes)
            except Exception:
                pass
        # Draft values changed: re-tint from the cached spans without
        # re-parsing, re-validating, or restatting.
        try:
            folded = getattr(self, "_folded_text", None) or self._display_content()
            self.query_one("#plan-approval-content", Static).update(  # type: ignore[attr-defined]
                self._document_renderable(folded)
            )
        except Exception:
            pass

    def _scroll_to_focused_decision(self) -> None:
        if not self.has_decisions or not self.is_mounted:  # type: ignore[attr-defined]
            return
        try:
            rows = self.query_one("#plan-decision-rows", PlanDecisionRows)  # type: ignore[attr-defined]
            focused_id = rows.focused_id
        except Exception:
            return
        if not focused_id:
            return
        # Keypress path: only the cached spans, fold map, and folded text.
        folded = getattr(self, "_folded_text", None)
        if folded is None:
            try:
                folded = self._display_content()
            except Exception:
                return
        target = scroll_target_for_decision(
            focused_id, self._callout_spans, folded, self._fold_map
        )
        if target is None:
            return
        try:
            scroll = self.query_one("#plan-approval-scroll", VerticalScroll)  # type: ignore[attr-defined]
            scroll.scroll_to(y=target, animate=False)
        except Exception:
            pass

    def compose(self) -> ComposeResult:
        """Compose the modal layout."""
        rail_classes = "gate-review-actions"
        if self.has_decisions:  # type: ignore[attr-defined]
            rail_classes += " gate-review-actions--decisions"
        legend = self._is_legend_review()
        shell_classes = (
            "gate-review-shell plan-legend-review" if legend else "gate-review-shell"
        )
        with Container(
            id="plan-approval-container",
            classes=shell_classes,
        ):
            yield Static(
                self._build_title_markup(),
                id="plan-approval-title",
                classes="gate-review-header",
            )
            if legend:
                yield Static(
                    self._legend_subheader_text(),
                    id="plan-legend-subheader",
                    classes="plan-legend-subheader",
                )

            with Container(classes="gate-review-body"):
                # Decision rails are a plain Vertical: every card stays
                # pinned on screen inside its own slot and the list fills
                # down to the docked Verdict. Decision-free rails keep the
                # scrolling container the compact Verdict needs.
                rail: Vertical | VerticalScroll
                if self.has_decisions:  # type: ignore[attr-defined]
                    rail = Vertical(classes=rail_classes)
                else:
                    rail = VerticalScroll(classes=rail_classes)
                with rail:
                    yield from self._compose_gate_actions(  # type: ignore[attr-defined]
                        compact=True,
                        captions={PLAN_EDIT_OPERATION_ID: "validated on save"},
                    )
                    yield Static(
                        self._settled_text or "",
                        id="plan-settled-banner",
                        classes=(
                            "gate-review-settled"
                            if self._settled_text is not None
                            else "gate-review-settled hidden"
                        ),
                    )
                    if self.has_decisions:  # type: ignore[attr-defined]
                        yield Static(
                            self._decisions_header(),
                            id="plan-decisions-header",
                            classes="gate-review-section-title",
                        )
                        try:
                            sheet_rows: list[dict[str, Any]] = list(
                                self._decision_draft.sheet().get("rows", [])
                            )
                        except Exception:
                            sheet_rows = []
                        yield PlanDecisionRows(
                            sheet_rows,
                            self._decision_definitions,
                            id="plan-decision-rows",
                            classes="plan-decision-rows",
                        )
                    # Compact docked Verdict: always composed so the rail never
                    # jumps. Line 1 = tale toggles, line 2 = branch submits,
                    # line 3 = full summary sentence (verdict only when empty).
                    with Container(id="plan-verdict", classes="plan-verdict"):
                        yield Static("Verdict", classes="gate-review-section-title")
                        yield GateBranchControls(
                            self._gate,
                            host_collected_properties=HOST_COLLECTED_PROPERTIES,
                            gate_keymaps=self._gate_keymaps,
                            id="plan-approval-branches",
                            classes="gate-branch-controls--stacked",
                            plan_compact=True,
                            plan_legend=legend,
                        )
                        yield Static(
                            self._verdict_summary_text(),
                            id="plan-verdict-summary",
                            classes="gate-review-verdict-summary",
                        )

                review_scroll = VerticalScroll(
                    id="plan-approval-scroll",
                    classes="gate-review-document",
                )
                review_scroll.border_title = Text(os.path.basename(self._plan_file))
                with review_scroll:
                    # First frame is already tinted: cache spans before the
                    # first content Static is yielded.
                    try:
                        _raw = (
                            self._plan_content
                            if self._plan_content is not None
                            else self._read_plan_file()
                        )
                        self._ensure_callout_spans(_raw)
                    except Exception:
                        pass
                    folded = self._display_content()
                    yield Static(
                        self._document_renderable(folded), id="plan-approval-content"
                    )

            yield Static(
                self._footer_text(),
                id="plan-approval-footer",
                classes="gate-review-footer",
            )

    def _decision_card_focused(self) -> bool:
        """Return True when a decision card currently owns keyboard focus."""
        if not self.is_mounted:  # type: ignore[attr-defined]
            # Mount focuses the first card when the plan has decisions.
            return bool(self.has_decisions)  # type: ignore[attr-defined]
        try:
            from textual.widget import Widget

            focused = self.screen.focused  # type: ignore[attr-defined]
            focused_id = focused.id if isinstance(focused, Widget) else ""
        except Exception:
            return False
        return isinstance(focused_id, str) and focused_id.startswith("plan-decision-")

    def _decision_sheet_open(self) -> bool:
        return bool(self.has_class("-decision-sheet"))  # type: ignore[attr-defined]

    def _refresh_footer(self) -> None:
        """Repaint the footer from the cached Enter badge; never recompute sheet."""
        if not self.is_mounted:  # type: ignore[attr-defined]
            return
        try:
            footer = self.query_one("#plan-approval-footer", Static)  # type: ignore[attr-defined]
            footer.update(self._footer_text())
        except Exception:
            pass

    def _set_decision_sheet(self, open_sheet: bool) -> None:
        if not self.has_decisions:  # type: ignore[attr-defined]
            return
        currently = self._decision_sheet_open()
        if currently == open_sheet:
            return
        self.set_class(open_sheet, "-decision-sheet")  # type: ignore[attr-defined]
        try:
            rows = self.query_one("#plan-decision-rows", PlanDecisionRows)  # type: ignore[attr-defined]
            rows.set_sheet_mode(open_sheet)
        except Exception:
            pass
        self._refresh_footer()

    def _footer_text(self, sheet: dict[str, Any] | None = None) -> Text:
        """Return footer hints with the declared primary action emphasized."""
        badge: Text | None
        try:
            if sheet is not None:
                badge = self._enter_badge(sheet)
                self._cached_enter_badge = badge  # type: ignore[attr-defined]
            else:
                badge = getattr(self, "_cached_enter_badge", None)
                if badge is None:
                    badge = self._enter_badge(None)
                    self._cached_enter_badge = badge  # type: ignore[attr-defined]
        except Exception:
            badge = getattr(self, "_cached_enter_badge", None)
        return plan_approval_footer_text(
            self._gate,
            self._gate_keymaps,
            self.gate_action_hints(separator="="),  # type: ignore[attr-defined]
            has_decisions=self.has_decisions,  # type: ignore[attr-defined]
            decision_focused=self._decision_card_focused(),
            sheet_open=self._decision_sheet_open(),
            enter_badge=badge,
            has_research=self._has_research(),
        )

    def render_reviewed_content(self, content: str) -> None:
        """Re-render the plan pane in place after an accepted edit action."""
        self._plan_content = content
        self._legend_summary = None
        self._legend_summary_cache = None
        self._research_refs_cache = None
        # Reload, not a keypress: refresh spans exactly once per content.
        try:
            self._ensure_callout_spans(content)
        except Exception:
            pass
        try:
            folded = self._ensure_fold_cache(content)
        except Exception:
            folded = content
        try:
            self.query_one("#plan-approval-content", Static).update(  # type: ignore[attr-defined]
                self._document_renderable(folded)
            )
        except Exception:
            pass
        self._refresh_legend_subheader()
        # Reload, not a keypress: refresh the cached coder route so in-gate
        # edits to `model:` appear immediately in the verdict summary.
        try:
            self._tale_coder_route_content = None  # type: ignore[attr-defined]
            self._cached_tale_coder_route = None  # type: ignore[attr-defined]
            self._tale_coder_route()
        except Exception:
            pass
        try:
            self.query_one("#plan-verdict-summary", Static).update(  # type: ignore[attr-defined]
                self._verdict_summary_text()
            )
        except Exception:
            pass
        self._refresh_footer()

    def _read_plan_file(self) -> str:
        """Read the plan file content."""
        expanded = os.path.expanduser(self._plan_file)
        try:
            with open(expanded, encoding="utf-8") as f:
                return f.read()
        except Exception as e:
            return f"[Error reading plan file: {e}]"

    def _sheet_or_plan_scroll(self) -> VerticalScroll:
        if self._decision_sheet_open():
            return self.query_one("#plan-decision-rows", PlanDecisionRows)  # type: ignore[attr-defined]
        return self.query_one("#plan-approval-scroll", VerticalScroll)  # type: ignore[attr-defined]

    def action_scroll_down(self) -> None:
        """Scroll the content down by half a page."""
        scroll = self._sheet_or_plan_scroll()
        height = scroll.scrollable_content_region.height
        scroll.scroll_relative(y=height // 2, animate=False)

    def action_scroll_up(self) -> None:
        """Scroll the content up by half a page."""
        scroll = self._sheet_or_plan_scroll()
        height = scroll.scrollable_content_region.height
        scroll.scroll_relative(y=-(height // 2), animate=False)

    def action_scroll_to_top(self) -> None:
        """Scroll the content to the very top."""
        self._sheet_or_plan_scroll().scroll_home(animate=False)

    def action_scroll_to_bottom(self) -> None:
        """Scroll the content to the very bottom."""
        self._sheet_or_plan_scroll().scroll_end(animate=False)
