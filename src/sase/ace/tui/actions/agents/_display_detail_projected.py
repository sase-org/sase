"""Agent detail-panel rendering helpers."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from ._display_helpers import (
    agents_inbox_detail_allowed,
    schedule_owned_inbox_detail_update,
)
from ._display_detail_render_base import AgentDetailRenderBase

if TYPE_CHECKING:
    from ...models import Agent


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


class ProjectedRecordDetailMixin(AgentDetailRenderBase):
    """Hydrate projected agent records before rendering their detail."""

    def _defer_projected_record_detail(self, current_agent: Agent) -> bool:
        """Start full-record hydration and defer detail rendering while pending."""
        import weakref

        from ...models._projected_record import (
            mark_projected_agent_hydration_attempted,
            mark_projected_agent_hydration_pending,
            projected_agent_needs_hydration,
            projected_agent_waiting_for_hydration,
        )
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

        if not projected_agent_waiting_for_hydration(current_agent):
            return False
        if not projected_agent_needs_hydration(current_agent):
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
            ),
            name="agents.projected_record_hydration",
            registry_attr="_projected_record_hydration_tasks",
        )
        if task is None:
            mark_projected_agent_hydration_pending(current_agent, False)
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
    ) -> None:
        """Load detail off-pump, then apply only to its current row generation."""
        from ...models._projected_record import (
            apply_projected_agent_record,
            load_projected_agent_record,
            mark_projected_agent_hydration_attempted,
            mark_projected_agent_hydration_pending,
        )

        artifact_dir = agent.index_record_dir
        if not artifact_dir:
            mark_projected_agent_hydration_pending(agent, False)
            mark_projected_agent_hydration_attempted(agent)
            return
        try:
            record, retryable = await asyncio.to_thread(
                load_projected_agent_record,
                artifact_dir,
            )
        finally:
            mark_projected_agent_hydration_pending(agent, False)

        if (
            not agents_inbox_detail_allowed(self)
            or getattr(self, "current_tab", None) != selected_tab
            or getattr(self, "_projected_record_selection_generation", 0)
            != selection_generation
        ):
            return
        current_agent = self._get_selected_agent()  # type: ignore[attr-defined]
        if (
            current_agent is not agent
            or current_agent.identity != agent_identity
            or current_agent.index_record_dir != artifact_dir
            or _projected_detail_row_version(current_agent) != row_version
        ):
            return
        if record is None:
            if not retryable:
                mark_projected_agent_hydration_attempted(agent)
                schedule_owned_inbox_detail_update(self)
            return
        from ...models.agent_groups import GroupingMode
        from ._display_panel_widgets_keys import painted_row_facts

        grouping_mode = getattr(self, "_grouping_mode", GroupingMode.STANDARD)
        before_facts = painted_row_facts(agent, grouping_mode)
        if not apply_projected_agent_record(
            agent,
            record,
            expected_artifact_dir=artifact_dir,
        ):
            return
        self._invalidate_agent_panel_cache()  # type: ignore[attr-defined]
        if painted_row_facts(agent, grouping_mode) != before_facts:
            refresh = getattr(self, "_refresh_panel_widgets", None)
            if callable(refresh):
                refresh(jump_hints=None)
            debounce = getattr(self, "_refresh_agents_display_debounced", None)
            if callable(debounce):
                debounce()
        self._kick_fast_lane_for_projected_row(agent)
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
