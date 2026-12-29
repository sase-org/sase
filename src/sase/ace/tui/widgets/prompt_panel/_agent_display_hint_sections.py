"""Whole-document hint renderers for named-proc, monitor, and gate agents."""

from __future__ import annotations

from collections.abc import Mapping

from rich.text import Text

from sase.ace.tui.llm_calls.report import SlowToolCallReportSpec

from ...models._session_turn_detail import turn_display_row
from ...models.agent import Agent
from ...models.fold_state import FoldLevel
from ._agent_display_header import AgentHeader
from ._agent_display_header_summary import detail_header_summary_is_complete
from ._agent_display_hint_annotators import (
    hint_gate_annotator,
    hint_monitor_annotator,
    hint_named_proc_annotator,
)
from ..decks.card_part import card_document, context_card, output_card
from ._agent_display_state import AgentHintRender, DetailHeaderSummary, HeaderHintState
from ._agent_gate_section import GATE_SECTION_ID, build_gate_output, build_gate_section
from ._traceback_section import append_traceback_hint
from ._agent_monitor_section import (
    MONITOR_SECTION_ID,
    build_monitor_output,
    build_monitor_section,
)
from ._agent_named_proc_section import (
    LEGACY_NAMED_PROC_SECTION_ID,
    NAMED_PROC_SECTION_ID,
    build_named_proc_output,
    build_named_proc_preview,
    build_named_proc_section,
    resolve_named_proc_fold_level,
)


def _publish_hint_cards(
    panel: object, header_text: AgentHeader, reply_text: Text
) -> object:
    """Publish Context/Reply hint cards, keeping the split blank-line free."""
    try:
        header_text.end = ""  # type: ignore[union-attr]
    except Exception:
        pass
    document = card_document(
        context_card(header_text),  # type: ignore[arg-type]
        output_card(reply_text),
    )
    return panel._prepare_cached_hint_renderable(document)  # type: ignore[attr-defined]


def render_named_proc_hint_document(
    panel: object,
    agent: Agent,
    header_text: AgentHeader,
    hint_counter: int,
    hint_mappings: dict[int, str],
    workspace_dir: str | None,
    lane_fold_level: FoldLevel,
    lane_fold_overrides: Mapping[str, FoldLevel],
    header_hint_state: HeaderHintState,
    tool_call_reports: dict[str, SlowToolCallReportSpec],
) -> AgentHintRender:
    """Render a named-proc agent's hint document and publish it to *panel*."""
    annotate, hint_count = hint_named_proc_annotator(
        hint_counter,
        hint_mappings,
        workspace_dir,
    )
    if isinstance(lane_fold_overrides, Mapping):
        section_level = lane_fold_overrides.get(
            NAMED_PROC_SECTION_ID,
            lane_fold_overrides.get(LEGACY_NAMED_PROC_SECTION_ID, lane_fold_level),
        )
    else:
        section_level = lane_fold_level
    for part in build_named_proc_preview(agent, annotate=annotate):
        if isinstance(part, Text):
            header_text.append_text(part)
    for part in build_named_proc_section(
        agent,
        panel_level=section_level,
        annotate=annotate,
    ):
        if isinstance(part, Text):
            header_text.append_text(part)
    hint_counter = hint_count()
    reply_text = Text()
    if agent.error_traceback:
        hint_counter = append_traceback_hint(
            reply_text,
            agent.error_traceback,
            hint_counter,
            hint_mappings,
            workspace_dir,
        )
    annotate_out, hint_count_out = hint_named_proc_annotator(
        hint_counter,
        hint_mappings,
        workspace_dir,
    )
    for part in build_named_proc_output(agent, annotate=annotate_out):
        if isinstance(part, Text):
            reply_text.append_text(part)
    hint_counter = hint_count_out()
    panel.update(_publish_hint_cards(panel, header_text, reply_text))  # type: ignore[attr-defined]
    return AgentHintRender(
        file_hints=hint_mappings,
        tool_call_reports=tool_call_reports,
        commit_views=header_hint_state.commit_views,
        glossary_reports=header_hint_state.glossary_reports,
        memory_reports=header_hint_state.memory_reports,
        memory_version_pins=header_hint_state.memory_version_pins,
        artifact_read_refs=header_hint_state.artifact_read_refs,
        header_enrichment_pending=False,
    )


def render_monitor_hint_document(
    panel: object,
    agent: Agent,
    header_text: AgentHeader,
    hint_counter: int,
    hint_mappings: dict[int, str],
    workspace_dir: str | None,
    lane_fold_level: FoldLevel,
    lane_fold_overrides: Mapping[str, FoldLevel],
    header_hint_state: HeaderHintState,
    tool_call_reports: dict[str, SlowToolCallReportSpec],
    summary: DetailHeaderSummary | None,
) -> AgentHintRender:
    """Render a monitor agent's hint document and publish it to *panel*."""
    annotate, hint_count = hint_monitor_annotator(
        hint_counter,
        hint_mappings,
        workspace_dir,
    )
    section_level = (
        lane_fold_overrides.get(MONITOR_SECTION_ID, lane_fold_level)
        if isinstance(lane_fold_overrides, Mapping)
        else lane_fold_level
    )
    shown = turn_display_row(agent, agent)
    for part in build_monitor_section(
        shown,
        panel_level=section_level,
        annotate=annotate,
    ):
        if isinstance(part, Text):
            header_text.append_text(part)
    hint_counter = hint_count()
    reply_text = Text()
    if agent.error_traceback:
        hint_counter = append_traceback_hint(
            reply_text,
            agent.error_traceback,
            hint_counter,
            hint_mappings,
            workspace_dir,
        )
    annotate_out, hint_count_out = hint_monitor_annotator(
        hint_counter,
        hint_mappings,
        workspace_dir,
    )
    for part in build_monitor_output(shown, annotate=annotate_out):
        if isinstance(part, Text):
            reply_text.append_text(part)
    hint_counter = hint_count_out()
    panel.update(_publish_hint_cards(panel, header_text, reply_text))  # type: ignore[attr-defined]
    if summary is None:
        panel._start_agent_detail_header_enrichment_from_context(agent)  # type: ignore[attr-defined]
    return AgentHintRender(
        file_hints=hint_mappings,
        tool_call_reports=tool_call_reports,
        commit_views=header_hint_state.commit_views,
        glossary_reports=header_hint_state.glossary_reports,
        memory_reports=header_hint_state.memory_reports,
        memory_version_pins=header_hint_state.memory_version_pins,
        artifact_read_refs=header_hint_state.artifact_read_refs,
        header_enrichment_pending=not detail_header_summary_is_complete(summary),
    )


def render_gate_hint_document(
    panel: object,
    agent: Agent,
    header_text: AgentHeader,
    hint_counter: int,
    hint_mappings: dict[int, str],
    workspace_dir: str | None,
    lane_fold_level: FoldLevel,
    lane_fold_overrides: Mapping[str, FoldLevel],
    header_hint_state: HeaderHintState,
    tool_call_reports: dict[str, SlowToolCallReportSpec],
    summary: DetailHeaderSummary | None,
) -> AgentHintRender:
    """Render a gate agent's hint document and publish it to *panel*."""
    annotate, hint_count = hint_gate_annotator(
        hint_counter,
        hint_mappings,
        workspace_dir,
    )
    section_level = (
        lane_fold_overrides.get(GATE_SECTION_ID, lane_fold_level)
        if isinstance(lane_fold_overrides, Mapping)
        else lane_fold_level
    )
    shown = turn_display_row(agent, agent)
    for part in build_gate_section(
        shown,
        panel_level=section_level,
    ):
        if isinstance(part, Text):
            header_text.append_text(part)
    # Gate sections are not annotated, but keep the counter protocol.
    hint_counter = hint_count()
    reply_text = Text()
    if agent.error_traceback:
        hint_counter = append_traceback_hint(
            reply_text,
            agent.error_traceback,
            hint_counter,
            hint_mappings,
            workspace_dir,
        )
    annotate_out, hint_count_out = hint_gate_annotator(
        hint_counter,
        hint_mappings,
        workspace_dir,
    )
    for part in build_gate_output(shown, annotate=annotate_out):
        if isinstance(part, Text):
            reply_text.append_text(part)
    hint_counter = hint_count_out()
    panel.update(_publish_hint_cards(panel, header_text, reply_text))  # type: ignore[attr-defined]
    if summary is None:
        panel._start_agent_detail_header_enrichment_from_context(agent)  # type: ignore[attr-defined]
    return AgentHintRender(
        file_hints=hint_mappings,
        tool_call_reports=tool_call_reports,
        commit_views=header_hint_state.commit_views,
        glossary_reports=header_hint_state.glossary_reports,
        memory_reports=header_hint_state.memory_reports,
        memory_version_pins=header_hint_state.memory_version_pins,
        artifact_read_refs=header_hint_state.artifact_read_refs,
        header_enrichment_pending=not detail_header_summary_is_complete(summary),
    )
