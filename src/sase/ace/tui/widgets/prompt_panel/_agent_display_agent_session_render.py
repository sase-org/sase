"""Agent-session-specific render paths for the agent prompt panel."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from rich.console import RenderableType
from rich.syntax import Syntax
from rich.text import Text

from ...models._session_turn_detail import turn_display_row
from ...models.agent import Agent
from ...models.fold_scale import AGENT_SESSION_FOLD_SCALE
from ...models.fold_state import FoldLevel
from ._agent_display_content import (
    get_phase_label,
    get_prompt_content,
    render_agent_reply_content,
    render_phase_divider,
    render_timestamp_divider,
)
from ._agent_display_agent_session import (
    effective_agent_session_fold_level,
    agent_session_turn_facts,
    agent_session_turn_rows,
)
from ._agent_session_reply_blocks import build_session_reply_blocks
from ._agent_display_header import AgentHeader
from ._agent_display_state import HeaderHintState
from ._agent_display_macro import (
    attach_raw_prompt_to_identity,
    memoize_raw_prompt,
    raw_prompt_hints_enabled,
)
from ._agent_gate_section import GateTextAnnotator, build_gate_phase
from ._agent_monitor_section import (
    MONITOR_SECTION_ID,
    MonitorTextAnnotator,
    build_monitor_phase,
)
from ._agent_macro_highlighting import (
    AgentPromptHighlightContext,
    agent_prompt_highlight_context,
    apply_authored_prompt_overlays,
)
from ._live_reply_follow import is_live_reply_agent, live_reply_region
from ._container_hint_text import container_text_with_file_hints
from ._file_path_hints import (
    has_file_path,
    iter_container_file_path_matches,
    iter_raw_prompt_container_file_path_matches,
    resolve_agent_workspace_dir,
)
from ._hint_caps import HintContentBudget
from ..decks.card_block import BlockSpreadOnly
from ..decks.card_part import card_document, context_card, reply_card
from ._agent_finalizer_receipt import append_finalizer_receipt
from ._helpers import append_section_heading
from ._traceback_section import build_traceback_block


class AgentSessionDisplayMixin:
    """Render agent-session sections and their file-hint variants."""

    if TYPE_CHECKING:

        def _display_raw_prompt(self, agent: Agent, raw_prompt: str) -> str: ...

        def _humanize_display_text(self, content: str) -> str: ...

        def _render_markdown(self, content: str) -> object: ...

        def _render_raw_prompt(
            self,
            agent: Agent,
            raw_prompt: str,
            humanized_raw_prompt: str,
            *,
            context: AgentPromptHighlightContext | None = None,
        ) -> Text: ...

        def _render_agent_prompt(
            self,
            agent: Agent,
            content: str,
            *,
            context: AgentPromptHighlightContext | None = None,
        ) -> RenderableType: ...

    def _update_agent_session_display(
        self,
        agent: Agent,
        header_text: AgentHeader,
        error_tb_syntax: Syntax | None,
        *,
        panel_level: object,
        section_fold_overrides: object,
        hint_state: HeaderHintState | None = None,
    ) -> None:
        """Render an agent-session container and its always-open conversation.

        Agent-session metadata still follows the shared two-level fold, while raw_prompt,
        prompt, and reply bodies remain fully visible at every level.
        ``hint_state`` only changes how that content is annotated.
        """
        shared_level = (
            panel_level if isinstance(panel_level, FoldLevel) else FoldLevel.COLLAPSED
        )
        level = effective_agent_session_fold_level("", shared_level)
        overrides = (
            section_fold_overrides
            if isinstance(section_fold_overrides, Mapping)
            else {}
        )
        context_parts: list[Any] = [header_text]
        hint_budget = HintContentBudget() if hint_state is not None else None

        error_level = effective_agent_session_fold_level("error", level, overrides)
        traceback_parts: list[Any] = []
        if error_tb_syntax is not None and error_level != FoldLevel.COLLAPSED:
            traceback_parts = build_traceback_block(error_tb_syntax)

        rendered_content_section = False
        raw_prompt = agent.get_raw_prompt_content()
        highlight_context = agent_prompt_highlight_context(
            self,
            agent,
            raw_prompt or "",
        )
        raw_prompt_text: Text | None = None
        if raw_prompt:
            humanized_raw_prompt = self._display_raw_prompt(agent, raw_prompt)
            raw_prompt_hinting = hint_state is not None and raw_prompt_hints_enabled(
                self
            )
            raw_prompt_text = (
                self._render_raw_prompt(
                    agent,
                    raw_prompt,
                    humanized_raw_prompt,
                    context=highlight_context,
                )
                if not raw_prompt_hinting
                else Text(humanized_raw_prompt)
            )
            if raw_prompt_hinting:
                assert hint_state is not None
                raw_prompt_text = self._agent_session_text_with_hints(
                    raw_prompt_text,
                    hint_state,
                    workspace_dir=hint_state.workspace_dir,
                    budget=hint_budget,
                    raw_prompt_agent=agent,
                    raw_prompt=raw_prompt,
                    semantic_context=highlight_context,
                )
            raw_prompt_detached = attach_raw_prompt_to_identity(
                self,
                header_text,
                raw_prompt_text,
            )
            if not raw_prompt_detached:
                append_section_heading(header_text, "AGENT RAW PROMPT")
                header_text.append_text(raw_prompt_text)
                header_text.append("\n")
                rendered_content_section = True
        if hint_state is None:
            memoize_raw_prompt(self, agent, raw_prompt_text)

        prompt_content = get_prompt_content(agent)
        if prompt_content:
            if rendered_content_section:
                header_text.append("\n")
                header_text.append("\u2500" * 50 + "\n", style="dim")
                header_text.append("\n")
            append_section_heading(header_text, "AGENT PROMPT")
            if hint_state is None:
                context_parts.append(
                    self._render_agent_prompt(
                        agent,
                        prompt_content,
                        context=highlight_context,
                    )
                )
            else:
                context_parts.append(
                    self._agent_session_text_with_hints(
                        self._humanize_display_text(prompt_content),
                        hint_state,
                        workspace_dir=hint_state.workspace_dir,
                        budget=hint_budget,
                        semantic_context=highlight_context,
                    )
                )
            rendered_content_section = True

        phases = agent_session_turn_rows(agent)
        # Use-site import: the presenter stays out of the TUI startup
        # closure (see test_tui_app_import_stays_under_startup_budget).
        from ._agent_questions_render import QuestionNumberCursor

        question_numbering = QuestionNumberCursor()
        monitor_level = effective_agent_session_fold_level(
            MONITOR_SECTION_ID, level, overrides
        )
        if hint_state is None:

            def render_phase(phase: Agent, block_id: str) -> list[Any]:
                if phase.is_monitor:
                    parts = build_monitor_phase(
                        turn_display_row(agent, phase),
                        panel_level=monitor_level,
                        scale=AGENT_SESSION_FOLD_SCALE,
                        block_id=block_id,
                    )
                    append_finalizer_receipt(parts, phase)
                    return parts
                if phase.is_gate:
                    return build_gate_phase(
                        turn_display_row(agent, phase),
                        block_id=block_id,
                        numbering=question_numbering,
                    )
                reply_renderables = render_agent_reply_content(
                    phase,
                    self._render_markdown,
                ) or [
                    Text(
                        "No response content yet.\n",
                        style="dim italic",
                    )
                ]
                if is_live_reply_agent(phase):
                    reply_renderables = [
                        live_reply_region(phase.identity, reply_renderables)
                    ]
                parts = [
                    render_phase_divider(
                        get_phase_label(phase),
                        phase.run_start_time or phase.start_time,
                        block_id=block_id,
                    ),
                    *reply_renderables,
                ]
                append_finalizer_receipt(parts, phase)
                return parts

        else:

            def render_phase(phase: Agent, block_id: str) -> list[Any]:
                if phase.is_monitor:
                    parts = build_monitor_phase(
                        turn_display_row(agent, phase),
                        annotate=self._monitor_phase_annotator(
                            phase, hint_state, hint_budget
                        ),
                        block_id=block_id,
                    )
                    append_finalizer_receipt(parts, phase)
                    return parts
                if phase.is_gate:
                    return build_gate_phase(
                        turn_display_row(agent, phase),
                        annotate=self._gate_phase_annotator(
                            phase, hint_state, hint_budget
                        ),
                        block_id=block_id,
                        numbering=question_numbering,
                    )
                parts = [
                    render_phase_divider(
                        get_phase_label(phase),
                        phase.run_start_time or phase.start_time,
                        block_id=block_id,
                    ),
                    *(
                        self._agent_session_reply_renderables_with_hints(
                            phase,
                            hint_state,
                            budget=hint_budget,
                        )
                        or [
                            Text(
                                "No response content yet.\n",
                                style="dim italic",
                            )
                        ]
                    ),
                ]
                append_finalizer_receipt(parts, phase)
                return parts

        reply_heading, reply_blocks = build_session_reply_blocks(
            phases,
            agent_session_turn_facts(agent),
            render_phase=render_phase,
        )
        reply_parts: list[Any] = [
            *traceback_parts,
            BlockSpreadOnly(reply_heading),
            *reply_blocks,
        ]

        renderable: object = card_document(
            context_card(*context_parts),
            reply_card(*reply_parts),
        )
        if hint_state is not None:
            prepare_hint_renderable = getattr(
                self,
                "_prepare_cached_hint_renderable",
                None,
            )
            if callable(prepare_hint_renderable):
                renderable = prepare_hint_renderable(renderable)
        self.update(renderable)  # type: ignore[attr-defined]

    def _agent_session_text_with_hints(
        self,
        content: str | Text,
        hint_state: HeaderHintState,
        *,
        workspace_dir: str | None,
        budget: HintContentBudget | None,
        raw_prompt_agent: Agent | None = None,
        raw_prompt: str | None = None,
        semantic_context: AgentPromptHighlightContext | None = None,
    ) -> Text:
        """Return one visible agent-session content fragment with numbered paths."""
        include_raw_prompt = raw_prompt_agent is not None and raw_prompt is not None
        text = container_text_with_file_hints(
            content,
            hint_state,
            workspace_dir=workspace_dir,
            budget=budget,
            matcher=(
                iter_raw_prompt_container_file_path_matches
                if include_raw_prompt
                else iter_container_file_path_matches
            ),
        )
        context = semantic_context
        if context is None and include_raw_prompt and raw_prompt_agent is not None:
            context = agent_prompt_highlight_context(
                self,
                raw_prompt_agent,
                raw_prompt or "",
            )
        if context is None:
            return text

        hint_spans = tuple(text.spans)
        apply_authored_prompt_overlays(
            text,
            text.plain,
            context,
            include_macro=include_raw_prompt,
            hint_spans=hint_spans,
        )
        return text

    @staticmethod
    def _agent_session_member_hint_workspace(agent: Agent, content: str) -> str | None:
        """Resolve a phase workspace only when its visible text has a path."""
        if not has_file_path(content):
            return None
        return resolve_agent_workspace_dir(
            agent.effective_workspace_num,
            agent.project_file,
            agent.workspace_dir,
        )

    def _monitor_phase_annotator(
        self,
        phase: Agent,
        hint_state: HeaderHintState,
        budget: HintContentBudget | None,
    ) -> MonitorTextAnnotator:
        """Annotate a monitor command or log against the phase workspace."""

        def annotate(content: str | Text) -> Text:
            text = content if isinstance(content, Text) else Text(content)
            return self._agent_session_text_with_hints(
                text,
                hint_state,
                workspace_dir=self._agent_session_member_hint_workspace(
                    phase, text.plain
                ),
                budget=budget,
            )

        return annotate

    def _gate_phase_annotator(
        self,
        phase: Agent,
        hint_state: HeaderHintState,
        budget: HintContentBudget | None,
    ) -> GateTextAnnotator:
        """Annotate a gate decision or log against the phase workspace."""

        def annotate(content: str | Text) -> Text:
            text = content if isinstance(content, Text) else Text(content)
            return self._agent_session_text_with_hints(
                text,
                hint_state,
                workspace_dir=self._agent_session_member_hint_workspace(
                    phase, text.plain
                ),
                budget=budget,
            )

        return annotate

    def _agent_session_reply_renderables_with_hints(
        self,
        agent: Agent,
        hint_state: HeaderHintState,
        *,
        budget: HintContentBudget | None,
    ) -> list[object]:
        """Render one fully-open agent-session phase reply with phase-local hints."""
        renderables: list[object] = []
        chunks = agent.get_timestamped_reply_chunks()
        if chunks:
            visible_chunks = [
                (
                    timestamp,
                    self._humanize_display_text(chunk_text.strip())
                    if chunk_text.strip()
                    else "",
                )
                for timestamp, chunk_text in chunks
            ]
            workspace_dir = self._agent_session_member_hint_workspace(
                agent,
                "\n".join(content for _timestamp, content in visible_chunks),
            )
            for timestamp, content in visible_chunks:
                renderables.append(render_timestamp_divider(timestamp))
                if content:
                    renderables.append(
                        self._agent_session_text_with_hints(
                            content,
                            hint_state,
                            workspace_dir=workspace_dir,
                            budget=budget,
                        )
                    )
            return renderables

        reply_content = (
            agent.get_live_reply_content()
            or agent.get_response_content()
            or agent.get_chat_response_content()
        )
        if reply_content:
            reply_content = self._humanize_display_text(reply_content)
            renderables.append(
                self._agent_session_text_with_hints(
                    reply_content,
                    hint_state,
                    workspace_dir=self._agent_session_member_hint_workspace(
                        agent,
                        reply_content,
                    ),
                    budget=budget,
                )
            )
        return renderables
