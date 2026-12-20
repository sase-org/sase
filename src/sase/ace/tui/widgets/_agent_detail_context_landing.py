"""Stopped-agent Context landing for AgentDetail's Main deck."""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from sase.agent.status_buckets import is_pending_plan_review_status
from sase.ace.tui.util.pane_grid import focus_pane

from ..models.agent_session_members import (
    concrete_agent_session_turn_rows,
    gate_row_is_settled,
    is_sequential_agent_session_container,
)
from ..models.agent_status import is_stopped_agent
from .decks.card_part import CONTEXT_CARD_ID
from .decks.model import DeckId


_REVIEW_LANES = frozenset({"plan-bead", "questions"})


def _agent_prefers_transient_context_landing(agent: Any) -> bool:
    """Return whether a stopped inbox row should temporarily land on Context."""
    try:
        if (
            not is_stopped_agent(agent)
            or agent.is_clan_container
            or agent.is_named_proc
            or getattr(agent, "_archive_read_only", False)
        ):
            return False
    except Exception:
        return False

    if is_pending_plan_review_status(getattr(agent, "status", None)):
        return True
    if getattr(agent, "status", None) == "QUESTION":
        return True

    try:
        if agent.is_gate and not gate_row_is_settled(agent):
            return True
        if is_sequential_agent_session_container(agent):
            return any(
                turn.is_gate and not gate_row_is_settled(turn)
                for turn in concrete_agent_session_turn_rows(agent)
            )
    except Exception:
        return False
    return False


@dataclass
class _MainContextLanding:
    """One in-memory request to keep a stopped agent on Main Context."""

    identity: tuple[object, ...]
    pane_id: int
    sticky: bool = True
    landed: bool = False


class AgentDetailContextLandingMixin:
    """Focus Main and land a selected agent's complete document on Context."""

    _main_context_landing: _MainContextLanding | None
    _current_agent: Any | None
    _current_tribe_identity: Any | None

    def request_main_context_landing(
        self, identity: tuple[object, ...], *, sticky: bool = True
    ) -> None:
        """Request a sticky Context landing for ``identity`` (the `,J` action)."""
        try:
            area = self.deck_area  # type: ignore[attr-defined]
            state = area.state
            focused_index = state.focused
            focused_panel = area.panel(focused_index)
        except Exception:
            return

        pane_id = focused_index
        if focused_panel.deck is not DeckId.MAIN:
            try:
                main_panels = tuple(area.panels_showing(DeckId.MAIN))
            except Exception:
                main_panels = ()
            if main_panels:
                recent = tuple(state.grid.recent)
                ordered = sorted(
                    main_panels,
                    key=lambda panel: (
                        recent.index(panel.panel_index)
                        if panel.panel_index in recent
                        else len(recent)
                    ),
                )
                pane_id = ordered[0].panel_index
                if pane_id != focused_index:
                    try:
                        self._apply_deck_area_state(  # type: ignore[attr-defined]
                            replace(state, grid=focus_pane(state.grid, pane_id))
                        )
                    except Exception:
                        return
                    self._notify_deck_state_changed()  # type: ignore[attr-defined]
            else:
                try:
                    self.show_deck(focused_index, DeckId.MAIN)  # type: ignore[attr-defined]
                except Exception:
                    return
                self._notify_deck_state_changed()  # type: ignore[attr-defined]

        if sticky:
            try:
                self.set_deck_preferred_card(  # type: ignore[attr-defined]
                    pane_id, CONTEXT_CARD_ID, DeckId.MAIN
                )
            except Exception:
                pass
        self._main_context_landing = _MainContextLanding(identity, pane_id, sticky)
        self._maybe_apply_main_context_landing()

    def request_transient_main_context_landing(self, agent: Any) -> None:
        """Temporarily land eligible Inbox selections on Context without stickiness."""
        request = self._main_context_landing
        if not _agent_prefers_transient_context_landing(agent):
            if request is not None and not request.sticky:
                self._clear_main_context_landing()
            return
        if getattr(self, "_current_attempt_number", None) is not None:
            return
        identity = agent.identity
        if request is not None and request.identity == identity:
            return
        try:
            mains = tuple(self.deck_area.panels_showing(DeckId.MAIN))  # type: ignore[attr-defined]
        except Exception:
            return
        if not mains:
            return
        self._main_context_landing = _MainContextLanding(
            identity, mains[0].panel_index, False
        )
        self._maybe_apply_main_context_landing()

    def effective_main_preferred_card(
        self, panel_index: int, persisted_preferred: str | None
    ) -> str | None:
        """Apply the active non-sticky landing without changing saved preference."""
        request = self._main_context_landing
        if (
            request is not None
            and not request.sticky
            and self._main_context_landing_matches()
        ):
            return CONTEXT_CARD_ID
        del panel_index
        return persisted_preferred

    def _main_context_landing_matches(self) -> bool:
        """Return whether the pending request still names the selected agent."""
        request = self._main_context_landing
        if request is None:
            return False
        try:
            return (
                self._current_tribe_identity is None
                and self._current_agent is not None
                and self._current_agent.identity == request.identity
            )
        except Exception:
            return False

    def _main_context_landing_lanes_settled(self) -> bool:
        """Check the selected row's cached PLAN and QUESTIONS lanes without I/O."""
        agent = self._current_agent
        if agent is None:
            return False
        try:
            source = self._deck_source_panel()  # type: ignore[attr-defined]
            from .prompt_panel._agent_display_header_summary_cache import (
                get_cached_detail_header_summary,
            )

            summary = get_cached_detail_header_summary(source, agent)
        except Exception:
            source = None
            summary = None
        if summary is not None:
            return _REVIEW_LANES <= summary.ready_lanes
        try:
            request = getattr(source, "_agent_detail_header_request", None)
            active = request is not None and request.agent_identity == agent.identity
        except Exception:
            active = False
        if active:
            return False
        try:
            doc = self._main_deck_document  # type: ignore[attr-defined]
            if doc is not None and not doc.partial:
                return True
        except Exception:
            pass
        return False

    def _maybe_apply_main_context_landing(self) -> None:
        """Land fresh complete documents after PLAN and QUESTIONS have settled."""
        request = self._main_context_landing
        if (
            request is None
            or request.landed
            or not self._main_context_landing_matches()
        ):
            return
        if not self._main_context_landing_lanes_settled():
            return
        try:
            area = self.deck_area  # type: ignore[attr-defined]
            visible_ids = {panel.panel_index for panel in area.visible_panels()}
        except Exception:
            return
        panels = (
            (area.panel(request.pane_id),)
            if request.sticky
            else tuple(
                area.panel(panel.panel_index)
                for panel in area.panels_showing(DeckId.MAIN)
            )
        )
        t = 0
        n = 0
        for panel in panels:
            try:
                if (
                    panel.panel_index not in visible_ids
                    or panel.deck is not DeckId.MAIN
                ):
                    continue
                t += 1
                document = panel._main_document
                if document.partial or document.subject != self.metadata_identity:  # type: ignore[attr-defined]
                    continue
                card_id = (
                    CONTEXT_CARD_ID
                    if document.card(CONTEXT_CARD_ID) is not None
                    else document.cards[0].card_id
                    if document.cards
                    else None
                )
                if (
                    card_id is not None
                    and panel.land_main_card_top(card_id) is not None
                ):
                    n += 1
            except Exception:
                continue
        request.landed = bool(t) and n >= t

    def _clear_main_context_landing_for_pane(self, pane_id: int) -> None:
        """Clear a landing when its Main pane is explicitly changed away."""
        request = self._main_context_landing
        if request is not None and (not request.sticky or pane_id == request.pane_id):
            self._clear_main_context_landing()

    def _clear_main_context_landing(self) -> None:
        """Drop the pending landing request."""
        self._main_context_landing = None


__all__ = [
    "AgentDetailContextLandingMixin",
]
