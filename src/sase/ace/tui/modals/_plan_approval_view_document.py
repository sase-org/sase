"""Document rendering and scroll behavior for plan approval views."""

from __future__ import annotations

from typing import Any

from textual.containers import VerticalScroll
from textual.widgets import Static

from ..util.frontmatter_syntax import markdown_document_syntax, tinted_document_text
from ._plan_approval_view_state import PlanApprovalViewState
from .plan_decision_document import (
    cache_callout_spans,
    fold_plan_decisions_content,
    scroll_target_for_decision,
)
from .plan_decision_rows import PlanDecisionRows


class PlanApprovalDocumentMixin(PlanApprovalViewState):
    """Provide plan document rendering and scrolling behavior."""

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
