"""Agent detail-panel rendering helpers."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ...models._projected_record_detail import projected_agent_hydration_is_pending

from ._display_helpers import (
    agents_inbox_detail_allowed,
    schedule_owned_inbox_detail_update,
)
from ._display_detail_render_base import AgentDetailRenderBase

if TYPE_CHECKING:
    from sase.core.agent_scan_wire import AgentArtifactRecordWire

    from ...models import Agent
    from ...models._session_turn_detail import TurnDetailRequest


def _projected_detail_row_version(agent: Agent) -> tuple[object, ...]:
    """Snapshot compact facts that identify the selected row generation."""
    return (
        agent.identity,
        agent.record_shape,
        agent.index_record_dir,
        agent.status,
        agent.pid,
        agent.process_identity,
        agent.raw_suffix,
        repr(agent.step_output),
    )


#: Delay before the first reread of a busy index, doubled up to the maximum.
_BUSY_RETRY_BASE_SECONDS = 0.5
_BUSY_RETRY_MAX_SECONDS = 8.0


@dataclass(slots=True)
class _BusyHold:
    """A selection whose last read met a busy index.

    While ``holding``, scheduled paints go through with the facts at hand
    instead of deferring to another read.
    """

    generation: int
    attempts: int = 0
    holding: bool = False


class ProjectedRecordDetailMixin(AgentDetailRenderBase):
    """Hydrate projected agent records before rendering their detail."""

    _projected_record_busy_state: _BusyHold | None = None

    def _defer_projected_record_detail(self, current_agent: Agent) -> bool:
        """Start one read for the selection, and defer rendering while it runs.

        The selected row and the monitor and gate turns it renders are checked
        separately: a full row can have members that still lack their detail.
        """
        import weakref

        from ...models._projected_record import (
            mark_projected_agent_hydration_attempted,
            mark_projected_agent_hydration_pending,
            projected_agent_waiting_for_hydration,
        )
        from ...models._session_turn_detail import turn_detail_requests
        from ...util.pump_tasks import spawn_pump_free_task

        selected_ref = getattr(self, "_projected_record_selected_agent_ref", None)
        selected_before = selected_ref() if callable(selected_ref) else None
        selection_generation = getattr(
            self, "_projected_record_selection_generation", 0
        )
        if selected_before is not current_agent:
            selection_generation += 1
            self._projected_record_selection_generation = selection_generation  # type: ignore[attr-defined]
            self._projected_record_selected_agent_ref = weakref.ref(current_agent)  # type: ignore[attr-defined]

        record_waiting = projected_agent_waiting_for_hydration(current_agent)
        turn_requests = turn_detail_requests(current_agent)
        if not record_waiting and not turn_requests:
            return False
        hold = self._projected_record_busy_hold(selection_generation)
        if hold is not None and hold.holding:
            return False
        if projected_agent_hydration_is_pending(current_agent):
            return True

        mark_projected_agent_hydration_pending(current_agent, True)
        task = spawn_pump_free_task(
            self,
            self._hydrate_projected_record_detail(
                current_agent.identity,
                current_agent,
                _projected_detail_row_version(current_agent),
                selection_generation,
                getattr(self, "current_tab", None),
                turn_requests,
            ),
            name="agents.projected_record_hydration",
            registry_attr="_projected_record_hydration_tasks",
        )
        if task is None:
            mark_projected_agent_hydration_pending(current_agent, False)
            if record_waiting:
                mark_projected_agent_hydration_attempted(current_agent)
            return False
        return True

    async def _hydrate_projected_record_detail(
        self,
        agent_identity: tuple[object, ...],
        agent: Agent,
        row_version: tuple[object, ...],
        selection_generation: int,
        selected_tab: object,
        turn_requests: tuple[TurnDetailRequest, ...] = (),
    ) -> None:
        """Load detail off-pump, then apply only to its current row generation."""
        from ...models._projected_record import (
            load_projected_selection_detail,
            mark_projected_agent_hydration_attempted,
            mark_projected_agent_hydration_pending,
            projected_agent_waiting_for_hydration,
        )
        from ...models._session_turn_detail import retain_turn_details

        record_waiting = projected_agent_waiting_for_hydration(agent)
        artifact_dir = agent.index_record_dir if record_waiting else None
        try:
            loaded = await asyncio.to_thread(
                load_projected_selection_detail, artifact_dir, turn_requests
            )
        finally:
            mark_projected_agent_hydration_pending(agent, False)

        if (
            not agents_inbox_detail_allowed(self)
            or getattr(self, "current_tab", None) != selected_tab
            or self._get_selected_agent() is not agent  # type: ignore[attr-defined]
        ):
            return
        if (
            getattr(self, "_projected_record_selection_generation", 0)
            != selection_generation
            or agent.identity != agent_identity
            or _projected_detail_row_version(agent) != row_version
        ):
            # The same row was left and selected again, or changed in place,
            # and its paint deferred to this read. Let it start a current one.
            schedule_owned_inbox_detail_update(self)
            return
        if loaded.retryable:
            self._hold_projected_record_read(selection_generation)
            return
        self._projected_record_busy_state = None

        # Members first: applying the selected row's record does not change
        # them, and either half may be missing without hiding the other.
        turns_changed = retain_turn_details(agent, loaded.turn_details)
        record_applied = False
        if artifact_dir:
            if loaded.record is None:
                mark_projected_agent_hydration_attempted(agent)
            else:
                record_applied = self._apply_projected_record(
                    agent, loaded.record, artifact_dir
                )
                if not record_applied and not turns_changed:
                    return
        if record_applied or turns_changed:
            self._kick_fast_lane_for_projected_row(agent)
        schedule_owned_inbox_detail_update(self)

    def _apply_projected_record(
        self,
        agent: Agent,
        record: AgentArtifactRecordWire,
        artifact_dir: str,
    ) -> bool:
        """Hydrate the selected row, and repaint its list row if it moved."""
        from ...models._projected_record import apply_projected_agent_record
        from ...models.agent_groups import GroupingMode
        from ._display_panel_widgets_keys import painted_row_facts

        grouping_mode = getattr(self, "_grouping_mode", GroupingMode.STANDARD)
        before_facts = painted_row_facts(agent, grouping_mode)
        if not apply_projected_agent_record(
            agent,
            record,
            expected_artifact_dir=artifact_dir,
        ):
            return False
        self._invalidate_agent_panel_cache()  # type: ignore[attr-defined]
        if painted_row_facts(agent, grouping_mode) != before_facts:
            refresh = getattr(self, "_refresh_panel_widgets", None)
            if callable(refresh):
                refresh(jump_hints=None)
            debounce = getattr(self, "_refresh_agents_display_debounced", None)
            if callable(debounce):
                debounce()
        return True

    def _projected_record_busy_hold(self, generation: int) -> _BusyHold | None:
        """Return the busy-index state of the current selection, if any."""
        hold = self._projected_record_busy_state
        return hold if hold is not None and hold.generation == generation else None

    def _hold_projected_record_read(self, generation: int) -> None:
        """Paint what is known after a busy read, then read again later.

        The index can stay locked on a host where nothing else refreshes the
        roster, so the retry has its own timer. It backs off, and it ends when
        the selection changes or a read gets through.
        """
        hold = self._projected_record_busy_hold(generation)
        if hold is None:
            hold = _BusyHold(generation)
            self._projected_record_busy_state = hold
        delay = min(
            _BUSY_RETRY_BASE_SECONDS * 2**hold.attempts, _BUSY_RETRY_MAX_SECONDS
        )
        set_timer = getattr(self, "set_timer", None)
        if not callable(set_timer):
            return

        def retry() -> None:
            if (
                self._projected_record_busy_hold(generation) is not hold
                or getattr(self, "_projected_record_selection_generation", 0)
                != generation
            ):
                return
            hold.holding = False
            schedule_owned_inbox_detail_update(self)

        hold.attempts = min(hold.attempts + 1, 16)
        hold.holding = True
        set_timer(delay, retry, name="agents.projected_record_retry")
        if hold.attempts == 1:
            schedule_owned_inbox_detail_update(self)

    def _kick_fast_lane_for_projected_row(self, agent: Agent) -> None:
        """Refresh a hydrated projected row and start Fast-Lane enrichment.

        Hydration already paid the record load, so the row must not wait
        another 150 ms for Fast-Lane: update the immediate header when needed,
        then kick the panel's enrichment worker so Fast-Lane lanes resolve
        ahead of the debounced full update (which still follows for the rest).
        If a complete document for this subject is already shown, only
        enrichment is kicked and that document stays intact.
        """
        from textual.css.query import NoMatches

        from ...widgets import AgentDetail

        if not agents_inbox_detail_allowed(self):
            return
        try:
            agent_detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
        except (NoMatches, KeyError, LookupError):
            return
        try:
            if agent_detail._current_attempt_number is not None:  # type: ignore[attr-defined]
                return
        except Exception:
            pass
        try:
            agent_detail.update_display_immediate(agent)
        except Exception:
            return
        try:
            prompt_panel = agent_detail.query_one("#agent-prompt-panel")
        except Exception:
            return
        try:
            set_context = getattr(prompt_panel, "set_agent_detail_render_context", None)
            if callable(set_context):
                set_context(
                    generation=agent_detail._agent_detail_generation,  # type: ignore[attr-defined]
                    attempt_view_mode=agent_detail._attempt_view_mode,  # type: ignore[attr-defined]
                    attempt_pinned_number=agent_detail._current_attempt_number,  # type: ignore[attr-defined]
                    is_current=agent_detail._is_agent_detail_render_current,  # type: ignore[attr-defined]
                )
        except Exception:
            pass
        kick = getattr(
            prompt_panel, "_start_agent_detail_header_enrichment_from_context", None
        )
        if callable(kick):
            try:
                kick(agent)
            except Exception:
                pass
