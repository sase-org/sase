"""Agent detail-panel rendering helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...util.trace import tui_trace
from ._display_detail_render_base import AgentDetailRenderBase

if TYPE_CHECKING:
    from sase.memory.legacy_glossary_read_report import GlossaryReadReportSpec
    from sase.memory.memory_read_report import MemoryReadReportSpec

    from ...artifact_reads import ArtifactReadRefSpec
    from ...llm_calls.report import SlowToolCallReportSpec
    from ...models import Agent
    from ...widgets import AgentDetail
    from ...widgets.prompt_panel._agent_display_state import CommitViewSpec


class AgentDetailSelectionMixin(AgentDetailRenderBase):
    """Keep selected proc observers and hinted detail state in sync."""

    _hint_mode_active: bool
    _hint_mappings: dict[int, str]
    _hint_commit_views: dict[int, CommitViewSpec]
    _hint_tool_call_reports: dict[str, SlowToolCallReportSpec]
    _hint_glossary_reports: dict[str, GlossaryReadReportSpec]
    _hint_memory_reports: dict[str, MemoryReadReportSpec]
    _hint_memory_version_pins: dict[int, object]
    _hint_artifact_read_refs: dict[str, ArtifactReadRefSpec]

    def _sync_selected_named_proc_detail_proc(
        self, current_agent: Agent | None
    ) -> None:
        """Ask the proc observer to hydrate log output for the selected named proc."""
        proc_id = (
            current_agent.proc_id
            if current_agent is not None and current_agent.is_named_proc
            else None
        )
        if getattr(self, "_selected_named_proc_detail_proc_id", None) == proc_id:
            return
        self._selected_named_proc_detail_proc_id = proc_id  # type: ignore[attr-defined]
        observer = getattr(self, "_proc_observer", None)
        old_token = getattr(self, "_selected_named_proc_tail_token", None)
        if old_token is not None:
            unsubscribe = getattr(observer, "unsubscribe_tail", None)
            if callable(unsubscribe):
                unsubscribe(old_token)
            self._selected_named_proc_tail_token = None  # type: ignore[attr-defined]
        if observer is None:
            return
        if proc_id is not None:
            subscribe = getattr(observer, "subscribe_tail", None)
            if callable(subscribe):
                self._selected_named_proc_tail_token = subscribe(proc_id)  # type: ignore[attr-defined]
                return
        set_detail_proc = getattr(observer, "set_detail_proc", None)
        request_poll = getattr(observer, "request_poll", None)
        if callable(set_detail_proc):
            set_detail_proc(proc_id)
        if callable(request_poll):
            request_poll()

    def _should_render_agent_detail_with_hints(self) -> bool:
        """Return whether Agents-tab detail repaints preserve active hints."""
        return self.current_tab == "agents" and bool(
            getattr(self, "_hint_mode_active", False)
        )

    def _render_agent_detail_with_hints(
        self,
        agent_detail: AgentDetail,
        current_agent: Agent,
    ) -> None:
        """Render the Agents detail prompt with hints and refresh hint state."""
        ready = getattr(self, "_agent_hint_render_ready", None)
        if ready is not None and not ready.is_set():
            return
        with tui_trace("agents.view_hints_refresh") as extra:
            extra["agent_session_container"] = (
                current_agent.is_agent_session_container_row
            )
            is_current = getattr(agent_detail, "hint_document_is_current", None)
            if callable(is_current) and is_current(current_agent):
                extra["cache"] = "current"
                return
            hint_render = agent_detail.update_display_with_hints(current_agent)
            extra["cache"] = "rebuilt"
            extra["hints"] = len(hint_render.file_hints)
            extra["commit_views"] = len(hint_render.commit_views)
            self._hint_mappings = hint_render.file_hints
            self._hint_commit_views = hint_render.commit_views
            self._hint_tool_call_reports = hint_render.tool_call_reports
            self._hint_glossary_reports = hint_render.glossary_reports
            self._hint_memory_reports = hint_render.memory_reports
            self._hint_memory_version_pins = hint_render.memory_version_pins
            self._hint_artifact_read_refs = hint_render.artifact_read_refs
