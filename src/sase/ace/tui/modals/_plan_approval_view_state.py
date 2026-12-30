"""Shared typed state for plan approval view mixins."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from rich.console import RenderableType
from rich.text import Text

from ..keymaps import GateModalKeymaps
from .gate_branch_controls import GateBranchData
from .plan_approval_results import PlanApprovalChoice
from .plan_decision_sheet import PlanDecisionDraft

if TYPE_CHECKING:
    from sase.sdd.plan_research import PlanResearchEntry
    from sase.tale_followup_routing import TaleFollowupModelRoute

    from .plan_approval_legend import LegendReviewSummary


class PlanApprovalViewState:
    """Attributes supplied by PlanApprovalModal to its view mixins."""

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
    _research_cache: tuple[str, tuple[PlanResearchEntry, ...]] | None
    _cached_tale_coder_route: TaleFollowupModelRoute | None
    _tale_coder_route_content: str | None

    def _read_plan_file(self) -> str:
        raise NotImplementedError

    def _is_legend_review(self) -> bool:
        raise NotImplementedError

    def _build_title_markup(self) -> str:
        raise NotImplementedError

    def _legend_subheader_text(self) -> Text:
        raise NotImplementedError

    def _refresh_legend_subheader(self) -> None:
        raise NotImplementedError

    def _decisions_header(self, sheet: dict[str, Any] | None = None) -> str:
        raise NotImplementedError

    def _enter_badge(self, sheet: dict[str, Any] | None = None) -> Text:
        raise NotImplementedError

    def _has_research(self) -> bool:
        raise NotImplementedError

    def _research_renderable(self) -> RenderableType:
        raise NotImplementedError

    def _refresh_research(self) -> None:
        raise NotImplementedError

    def _tale_coder_route(self) -> TaleFollowupModelRoute | None:
        raise NotImplementedError

    def _verdict_summary_text(self, sheet: dict[str, Any] | None = None) -> Text:
        raise NotImplementedError

    def _ensure_fold_cache(self, content: str) -> str:
        raise NotImplementedError

    def _ensure_callout_spans(self, content: str) -> None:
        raise NotImplementedError

    def _display_content(self) -> str:
        raise NotImplementedError

    def _document_renderable(self, folded: str) -> Any:
        raise NotImplementedError

    def _footer_text(self, sheet: dict[str, Any] | None = None) -> Text:
        raise NotImplementedError
