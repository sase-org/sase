"""Layout, footer, and scroll actions for plan approval views."""

from __future__ import annotations

import os
from typing import Any

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Container, Vertical, VerticalScroll
from textual.widgets import Static

from sase._plan_gate_shared import PLAN_EDIT_OPERATION_ID

from ._plan_approval_view_state import PlanApprovalViewState
from .gate_branch_controls import GateBranchControls
from .plan_approval_footer import plan_approval_footer_text
from .plan_approval_gate_data import HOST_COLLECTED_PROPERTIES
from .plan_decision_rows import PlanDecisionRows


class PlanApprovalLayoutMixin(PlanApprovalViewState):
    """Provide plan approval modal layout and footer behavior."""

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
            with VerticalScroll(
                id="plan-research",
                classes=(
                    "plan-research" if self._has_research() else "plan-research hidden"
                ),
                can_focus=False,
            ):
                yield Static(self._research_renderable(), id="plan-research-rows")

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
        self._research_cache = None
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
        self._refresh_research()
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
