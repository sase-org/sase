"""Shared typing surface for the agent detail rendering helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.memory.legacy_glossary_read_report import GlossaryReadReportSpec
    from sase.memory.memory_read_report import MemoryReadReportSpec

    from ...artifact_reads import ArtifactReadRefSpec
    from ...llm_calls.report import SlowToolCallReportSpec
    from ...models import Agent
    from ...util.debounce import DetailPanelDebouncer
    from ...widgets import AgentDetail, KeybindingFooter
    from ...widgets.prompt_panel._agent_display_state import CommitViewSpec
    from ._display_helpers import TabName


class AgentDetailRenderBase:
    """Declare members shared across the detail rendering mixins."""

    current_attempt_number: int | None
    current_tab: TabName
    refresh_interval: int
    _agent_detail_debouncer: DetailPanelDebouncer
    _hint_mode_active: bool
    _hint_mappings: dict[int, str]
    _hint_commit_views: dict[int, CommitViewSpec]
    _hint_tool_call_reports: dict[str, SlowToolCallReportSpec]
    _hint_glossary_reports: dict[str, GlossaryReadReportSpec]
    _hint_memory_reports: dict[str, MemoryReadReportSpec]
    _hint_memory_version_pins: dict[int, object]
    _hint_artifact_read_refs: dict[str, ArtifactReadRefSpec]

    if TYPE_CHECKING:

        def _sync_agents_onboarding(
            self,
            *,
            agent_detail: AgentDetail | None = None,
            footer_widget: KeybindingFooter | None = None,
        ) -> bool: ...

        def _apply_agent_footer_update(
            self,
            agent_detail: AgentDetail,
            footer_widget: KeybindingFooter,
            current_agent: Agent | None,
        ) -> None: ...

        def _focused_tribe_panel_context(self) -> object | None: ...

        def _sync_selected_named_proc_detail_proc(
            self, current_agent: Agent | None
        ) -> None: ...

        def _defer_projected_record_detail(self, current_agent: Agent) -> bool: ...

        def _should_render_agent_detail_with_hints(self) -> bool: ...

        def _render_agent_detail_with_hints(
            self, agent_detail: AgentDetail, current_agent: Agent
        ) -> None: ...

        def _apply_agent_detail_update(
            self, agent_detail: AgentDetail, footer_widget: KeybindingFooter
        ) -> None: ...
