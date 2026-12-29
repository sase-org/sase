"""Main agent render paths for the agent prompt panel."""

from __future__ import annotations

import logging
from typing import Any

from rich.text import Text

from ...agent_completion import agent_wait_status_maps_for_app
from ...models.agent import Agent, AgentType
from ...models._projected_record import resolve_step_output
from ...models._session_turn_detail import turn_display_row
from ...models.agent_session_members import agent_session_roster_container
from ...models.agent_hoods import agent_owns_sase_agent
from ...llm_calls.slow import slow_tool_call_threshold_ms_from_widget
from ._agent_display_attempts import (
    AgentAttemptDisplayMixin,
    render_merged_attempt_history,
    should_render_merged,
)
from ._agent_display_content import (
    get_phase_label,
    get_prompt_content,
    render_agent_reply_content,
    render_phase_divider,
    render_timestamp_divider,
)
from ._agent_clan_aggregation import get_cached_clan_section_snapshot
from ._agent_display_clan import (
    clan_disk_sections_for_fold_state,
    panel_fold_state_from_widget,
)
from ._agent_display_context import runner_capacity_for_app
from ._agent_display_agent_session_render import AgentSessionDisplayMixin
from ._agent_display_agent_session import legacy_followup_shell_facts
from ._agent_session_reply_blocks import (
    block_meta_for_session_turn,
    phase_card_block,
    session_reply_heading,
)
from ..decks.card_block import BlockSpreadOnly, card_block_id
from ._agent_display_header import build_header_text
from ._agent_display_header_summary import (
    clear_detail_header_summary_cache,
    publish_opened_workspaces_cache,
)
from ._agent_display_header_summary_cache import paint_detail_header_summary
from ._agent_display_hints import clear_agent_hint_render_cache
from ._live_reply_follow import is_live_reply_agent, live_reply_region
from ._agent_display_step_render import AgentStepDisplayMixin
from ._agent_display_macro import (
    attach_raw_prompt_to_identity,
    memoize_raw_prompt,
)
from ._agent_finalizer_receipt import append_finalizer_receipt
from ._agent_gate_section import build_gate_phase
from ._agent_monitor_section import MONITOR_SECTION_ID, build_monitor_phase
from ..decks.card_part import card_document, context_card, reply_card, summary_card
from ._helpers import append_section_heading, format_output
from ._member_roster import member_jump_map_publisher_for
from ._traceback_section import build_traceback_block
from ._agent_display_prompt_render import AgentPromptDisplayMixin
from ._agent_display_empty import AgentDisplayEmptyMixin

log = logging.getLogger(__name__)


class AgentDisplayRenderMixin(
    AgentAttemptDisplayMixin,
    AgentSessionDisplayMixin,
    AgentStepDisplayMixin,
    AgentDisplayEmptyMixin,
    AgentPromptDisplayMixin,
):
    """Core agent render paths for AgentPromptPanel."""

    # Reactive-ish field set by AgentDetail before calling update_display.
    attempt_view_mode: str = "merged"
    # When non-None, pin the prompt panel to the matching attempt_history
    # record. Exclusive with the merged / current-only toggle.
    attempt_pinned_number: int | None = None

    def _update_display_impl(self, agent: Agent) -> None:
        from ...models.agent_archive_view import agent_is_archive_read_only

        # Clan rows are synthetic containers. Their complete detail document
        # is derived from already-loaded members and must never probe agent
        # artifacts or append ordinary prompt/reply sections.
        if agent.is_clan_container:
            try:
                app = self.app  # type: ignore[attr-defined]
            except Exception:
                app = None
            fold_level, fold_overrides = panel_fold_state_from_widget(self)
            set_required = getattr(
                self,
                "set_clan_disk_sections_required",
                None,
            )
            if app is not None and callable(set_required):
                set_required(
                    clan_disk_sections_for_fold_state(
                        fold_level,
                        fold_overrides,
                    )
                )
            clan_neighbor_agents = None
            clan_resolver = getattr(app, "clan_neighbor_projection_for", None)
            if callable(clan_resolver):
                try:
                    clan_rows = clan_resolver(agent)
                    clan_neighbor_agents = tuple(row.agent for row in clan_rows)
                except Exception:
                    clan_neighbor_agents = None
            header_text, _error_tb_syntax = build_header_text(
                agent,
                unread_agent_ids=getattr(app, "_unread_completed_agent_ids", set()),
                clan_snapshot=get_cached_clan_section_snapshot(self, agent),
                clan_fold_level=fold_level,
                clan_section_fold_overrides=fold_overrides,
                clan_neighbor_agents=clan_neighbor_agents,
                member_jump_map_publisher=member_jump_map_publisher_for(app),
                detach_identity=getattr(self, "detaches_identity_header", False),
            )
            self.update(card_document(summary_card(header_text)))  # type: ignore[attr-defined]
            return

        # Attempt-pinned view: render the selected prior attempt's full error
        # + prompt + captured reply; skip all other rendering paths.
        if self.attempt_pinned_number is not None:
            self._render_attempt_pinned(
                agent,
                self.attempt_pinned_number,
                getattr(self, "detaches_identity_header", False),
            )
            return

        # Check if this is a top-level workflow agent that should display as workflow
        # Workflows with appears_as_agent=True should show as regular agents
        # Workflow children (steps) should show the normal agent view with prompt/chat
        if (
            agent.agent_type == AgentType.WORKFLOW
            and not agent.is_workflow_child
            and not agent.appears_as_agent
        ):
            self._update_workflow_display(agent)  # type: ignore[attr-defined]
            return

        summary = paint_detail_header_summary(self, agent)
        if summary is not None and "workspaces" in summary.ready_lanes:
            publish_opened_workspaces_cache(self, agent, summary.opened_workspaces)
        wait_status_maps = agent_wait_status_maps_for_app(getattr(self, "app", None))
        agent_status_buckets = (
            wait_status_maps.buckets if wait_status_maps is not None else None
        )
        clan_wait_member_statuses = (
            wait_status_maps.clan_member_statuses
            if wait_status_maps is not None
            else None
        )
        tribe_wait_bindings = (
            wait_status_maps.tribe_bindings if wait_status_maps is not None else None
        )
        lane_fold_level, lane_fold_overrides = panel_fold_state_from_widget(self)
        try:
            app = self.app  # type: ignore[attr-defined]
        except Exception:
            app = None
        lane_owner = agent_owns_sase_agent(agent)
        lane_summary_enabled = (
            agent.is_agent_session_container_row
            or lane_owner
            or agent_session_roster_container(agent) is not None
        )
        projection_resolver = getattr(app, "lane_neighbor_projection_for", None)
        lane_neighbors = (
            projection_resolver(agent)
            if lane_owner and callable(projection_resolver)
            else None
        )
        header_text, error_tb_syntax = build_header_text(
            agent,
            detach_identity=getattr(self, "detaches_identity_header", False),
            summary=summary,
            agent_status_buckets=agent_status_buckets,
            wait_status_maps=wait_status_maps,
            clan_wait_member_statuses=clan_wait_member_statuses,
            tribe_wait_bindings=tribe_wait_bindings,
            unread_agent_ids=getattr(app, "_unread_completed_agent_ids", set()),
            marked_agent_ids=getattr(app, "_marked_agents", set()),
            slow_tool_call_threshold_ms=slow_tool_call_threshold_ms_from_widget(self),
            lane_fold_level=lane_fold_level,
            lane_section_fold_overrides=lane_fold_overrides,
            lane_neighbors=lane_neighbors,
            runner_capacity=runner_capacity_for_app(app),
            member_jump_map_publisher=(
                member_jump_map_publisher_for(app) if lane_summary_enabled else None
            ),
        )

        if agent.is_agent_session_container_row:
            self._update_agent_session_display(
                agent,
                header_text,
                error_tb_syntax,
                panel_level=lane_fold_level,
                section_fold_overrides=lane_fold_overrides,
            )
            return

        if agent.is_named_proc:
            self._update_named_proc_display(
                agent,
                header_text,
                error_tb_syntax,
                panel_level=lane_fold_level,
                section_fold_overrides=lane_fold_overrides,
            )
            return

        # A monitor member's work is one supervised OS command, not an LLM
        # turn — it has no prompt file and its output is not prose.
        if agent.is_monitor:
            self._update_monitor_display(
                agent,
                header_text,
                error_tb_syntax,
                panel_level=lane_fold_level,
                section_fold_overrides=lane_fold_overrides,
            )
            return

        if agent.is_gate:
            self._update_gate_display(
                agent,
                header_text,
                error_tb_syntax,
                panel_level=lane_fold_level,
                section_fold_overrides=lane_fold_overrides,
            )
            return

        # Check if this is a bash/python workflow step - display differently
        if agent.is_workflow_child and agent.step_type in ("bash", "python"):
            self._update_bash_python_display(agent, header_text, error_tb_syntax)
            return

        # Check if this is a parallel workflow step - show output only, no prompt
        if agent.is_workflow_child and agent.step_type == "parallel":
            self._update_parallel_display(agent, header_text, error_tb_syntax)
            return

        # AGENT RAW PROMPT section
        raw_prompt = agent.get_raw_prompt_content()
        highlight_context = self._prompt_highlight_context(
            agent,
            raw_prompt or "",
        )
        raw_prompt_text: Text | None = None
        if raw_prompt:
            humanized_raw_prompt = self._display_raw_prompt(agent, raw_prompt)
            raw_prompt_text = self._render_raw_prompt(
                agent,
                raw_prompt,
                humanized_raw_prompt,
                context=highlight_context,
            )
            if not attach_raw_prompt_to_identity(self, header_text, raw_prompt_text):
                append_section_heading(header_text, "AGENT RAW PROMPT")
                header_text.append_text(raw_prompt_text)
                header_text.append("\n")
                header_text.append("\n")
                header_text.append("\u2500" * 50 + "\n", style="dim")
                header_text.append("\n")
        memoize_raw_prompt(self, agent, raw_prompt_text)

        # Expanded prompt is a separate file from raw_prompt.md.
        # ``agent_prompt_select`` never returns raw/canonical prompts, so an
        # archived run that retained only raw_prompt.md has no expanded
        # prompt. The identity header still carries the raw prompt; Reply
        # still paints from response.md.
        try:
            prompt_content = get_prompt_content(agent)
        except Exception:
            log.exception(
                "Failed to load expanded prompt for %s",
                getattr(agent, "identity", agent),
            )
            prompt_content = None

        prompt_syntax: Any | None = None
        if prompt_content:
            append_section_heading(header_text, "AGENT PROMPT")
            prompt_syntax = self._render_agent_prompt(
                agent,
                prompt_content,
                context=highlight_context,
            )
        elif not raw_prompt:
            if agent_is_archive_read_only(agent):
                from ...models.agent_archive_reader import ARCHIVE_MISSING_CONTEXT

                header_text.append(f"{ARCHIVE_MISSING_CONTEXT}\n", style="dim italic")
            else:
                header_text.append("No prompt file found.\n", style="dim italic")

        context = (
            context_card(header_text, prompt_syntax)
            if prompt_syntax is not None
            else context_card(header_text)
        )

        if prompt_content or agent_is_archive_read_only(agent):
            # For agents with follow-ups, show consolidated reply
            if agent.followup_agents:
                phases = (agent, *agent.followup_agents)
                facts = legacy_followup_shell_facts(agent)
                # Use-site import: the presenter stays out of the TUI
                # startup closure (see
                # test_tui_app_import_stays_under_startup_budget).
                from ._agent_questions_render import QuestionNumberCursor

                question_numbering = QuestionNumberCursor()

                def render_legacy_phase(phase: Agent, block_id: str) -> list[Any]:
                    if phase.is_monitor:
                        monitor_parts = build_monitor_phase(
                            turn_display_row(agent, phase),
                            panel_level=lane_fold_overrides.get(
                                MONITOR_SECTION_ID, lane_fold_level
                            ),
                            block_id=block_id,
                        )
                        append_finalizer_receipt(monitor_parts, phase)
                        return monitor_parts
                    if phase.is_gate:
                        return build_gate_phase(
                            turn_display_row(agent, phase),
                            block_id=block_id,
                            numbering=question_numbering,
                        )
                    legacy_parts: list[Any] = [
                        render_phase_divider(
                            get_phase_label(phase),
                            phase.run_start_time or phase.start_time,
                            block_id=block_id,
                        ),
                    ]
                    reply_renderables = render_agent_reply_content(
                        phase, self._render_markdown
                    )
                    if is_live_reply_agent(phase):
                        legacy_parts.append(
                            live_reply_region(phase.identity, reply_renderables)
                        )
                    else:
                        legacy_parts.extend(reply_renderables)
                    append_finalizer_receipt(legacy_parts, phase)
                    return legacy_parts

                legacy_blocks = []
                for number, (phase, phase_facts) in enumerate(
                    zip(phases, facts, strict=True)
                ):
                    block_id = card_block_id(phase.identity)
                    legacy_blocks.append(
                        phase_card_block(
                            phase,
                            render_legacy_phase(phase, block_id),
                            meta=block_meta_for_session_turn(phase_facts, number),
                        )
                    )
                reply_parts: list[Any] = [
                    *build_traceback_block(error_tb_syntax),
                    BlockSpreadOnly(session_reply_heading(len(phases))),
                    *legacy_blocks,
                ]

                self.update(  # type: ignore[attr-defined]
                    card_document(
                        context,
                        reply_card(*reply_parts),
                    )
                )
            # For completed or failed agents/steps, also show the response.
            # Archived RUNNING/WAITING rows reuse this static path.
            elif agent_is_archive_read_only(agent) or agent.status in (
                "DONE",
                "FAILED",
            ):
                reply_header = Text()
                append_section_heading(reply_header, "AGENT CHAT")

                response_content = agent.get_response_content()

                # Fallback: for workflow step agents, try step_output if no response file
                # Only use step_output when it has displayable content (_raw/_data),
                # not when it only contains meta_* metadata fields.
                step_output = resolve_step_output(agent)
                if (
                    response_content is None
                    and agent.is_workflow_child
                    and step_output is not None
                    and ("_raw" in step_output or "_data" in step_output)
                ):
                    response_content = format_output(step_output)

                reply_parts = [*build_traceback_block(error_tb_syntax)]

                chunks = agent.get_timestamped_reply_chunks()
                merge_history = should_render_merged(agent, self.attempt_view_mode)
                if chunks:
                    reply_parts.append(reply_header)
                    if merge_history:
                        reply_parts.extend(
                            render_merged_attempt_history(
                                agent,
                                self._render_markdown,
                            )
                        )
                    for ts, chunk_text in chunks:
                        reply_parts.append(render_timestamp_divider(ts))
                        content = chunk_text.strip()
                        if content:
                            reply_parts.append(self._render_markdown(content))
                elif response_content:
                    response_syntax = self._render_markdown(response_content)
                    reply_parts.append(reply_header)
                    if merge_history:
                        reply_parts.extend(
                            render_merged_attempt_history(
                                agent,
                                self._render_markdown,
                            )
                        )
                    reply_parts.append(response_syntax)
                else:
                    live_reply = (
                        agent.get_live_reply_content()
                        if agent_is_archive_read_only(agent)
                        else None
                    )
                    if live_reply:
                        # No final response file survived archiving: the
                        # retained live reply is a fragment, so the Reply
                        # card labels it partial. The ``·`` separator keeps
                        # the section id on ``agent-chat``.
                        reply_header = Text()
                        append_section_heading(reply_header, "AGENT CHAT · partial")
                        reply_parts.append(reply_header)
                        reply_parts.append(self._render_markdown(live_reply))
                    elif agent_is_archive_read_only(agent):
                        from ...models.agent_archive_reader import ARCHIVE_MISSING_REPLY

                        reply_header.append(
                            f"{ARCHIVE_MISSING_REPLY}\n", style="dim italic"
                        )
                        reply_parts.append(reply_header)
                    else:
                        reply_header.append(
                            "No response file found.\n", style="dim italic"
                        )
                        reply_parts.append(reply_header)

                append_finalizer_receipt(reply_parts, agent)
                self.update(  # type: ignore[attr-defined]
                    card_document(
                        context,
                        reply_card(*reply_parts),
                    )
                )
            else:
                # AGENT REPLY section for running agents
                reply_header = Text()
                append_section_heading(reply_header, "AGENT REPLY")

                reply_parts = [*build_traceback_block(error_tb_syntax)]
                live_reply = agent.get_live_reply_content()
                chunks = agent.get_timestamped_reply_chunks()
                merge_history = should_render_merged(agent, self.attempt_view_mode)
                reply_parts.append(reply_header)
                if merge_history:
                    reply_parts.extend(
                        render_merged_attempt_history(
                            agent,
                            self._render_markdown,
                        )
                    )
                current_reply_parts: list[Any] = []
                if chunks:
                    for ts, chunk_text in chunks:
                        current_reply_parts.append(render_timestamp_divider(ts))
                        content = chunk_text.strip()
                        if content:
                            current_reply_parts.append(self._render_markdown(content))
                elif live_reply:
                    current_reply_parts.append(self._render_markdown(live_reply))
                else:
                    current_reply_parts.append(
                        Text(
                            "Waiting for agent response...\n",
                            style="dim italic",
                        )
                    )
                if is_live_reply_agent(agent):
                    reply_parts.append(
                        live_reply_region(agent.identity, current_reply_parts)
                    )
                else:
                    reply_parts.extend(current_reply_parts)

                append_finalizer_receipt(reply_parts, agent)
                self.update(  # type: ignore[attr-defined]
                    card_document(
                        context,
                        reply_card(*reply_parts),
                    )
                )
        else:
            traceback_parts = build_traceback_block(error_tb_syntax)
            if traceback_parts:
                self.update(  # type: ignore[attr-defined]
                    card_document(
                        context,
                        reply_card(*traceback_parts),
                    )
                )
            else:
                self.update(card_document(context))  # type: ignore[attr-defined]
