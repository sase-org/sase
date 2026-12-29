"""Adapt the detail panel's conversation loaders into navigable pager sections.

Call only from the metadata document worker: the existing panel loaders do
cached disk I/O. Each lane can fail independently of metadata and other lanes.
"""

from __future__ import annotations

import json
from typing import cast

from rich.console import Group, RenderableType
from rich.text import Text

from sase.pager.document import PagerSection, RawSourceSpec
from sase.pager.link_context import agent_link_context
from sase.pager.owner import document_owner_from_path

from ...models._agent_clan_sections import ClanDiskSection, clan_section_member_rows
from ...models._projected_record import load_projected_selection_detail
from ...models._session_turn_detail import (
    turn_detail_requests,
    turn_detail_state,
    turn_display_copy,
    turn_display_row,
)
from ...models.agent import Agent
from ...models.agent_session_members import concrete_agent_session_turn_rows
from ...models.fold_state import FoldLevel
from ...widgets.prompt_panel._agent_clan_member_content import (
    load_clan_disk_member_snapshot,
)
from ...widgets.prompt_panel._agent_gate_section import build_gate_phase
from ...widgets.prompt_panel._agent_monitor_section import build_monitor_phase

_CONVERSATION_SECTIONS = (
    ("raw_prompt", "AGENT RAW PROMPT", "No raw prompt available."),
    ("prompt", "AGENT PROMPT", "No expanded prompt available."),
    ("reply", "AGENT REPLY", "No reply content available. Press r to refresh."),
)


def _tag_styled_raw_prompt_body(raw: str) -> Text:
    """Return an AGENT RAW PROMPT body with tagified refs (D5/D6).

    Stored prompts keep the canonical ``#<wf>:<key>`` form; the pager shows
    the ``+<name>`` tag form. The returned ``Text`` is deliberately plain:
    tag accents arrive through the pager highlighter's
    ``SyntaxRole.PROJECT_TAG`` spans, so Markdown and tag highlighting
    coexist instead of the body forcing a ``PRESERVED`` pass. Never raises.
    """
    try:
        from sase.project_display_names import humanize_vcs_refs_in_text

        humanized = humanize_vcs_refs_in_text(raw)
    except Exception:
        humanized = raw
    return Text(humanized)


_INDEX_BUSY_NOTICE = "The artifact index is busy. Press r to load the details.\n"


def _turn_member_views(
    agent: Agent, members: tuple[Agent, ...]
) -> tuple[dict[int, Agent], bool]:
    """Return monitor and gate members with their detail, and a busy flag.

    The pager can open or refresh before the panel has read a turn's detail.
    The missing ones are read here, in this worker, in one bounded call. The
    result only decorates temporary copies: the roster and the panel's own
    retained detail stay untouched.
    """
    requests = turn_detail_requests(agent, members)
    loaded = load_projected_selection_detail(None, requests)
    details = {
        id(member): detail
        for request, detail in loaded.turn_details
        if (member := request.member_ref()) is not None
    }
    views = {
        id(member): turn_display_copy(member, details[id(member)])
        if id(member) in details
        else turn_display_row(agent, member)
        for member in members
        if member.is_monitor or member.is_gate
    }
    return views, loaded.retryable


def build_agent_conversation_sections(agent: Agent) -> tuple[PagerSection, ...]:
    """Show each concrete member's conversation in the panel's member order."""
    if agent.is_clan_container:
        members = clan_section_member_rows(agent)
    elif agent.followup_agents:
        members = concrete_agent_session_turn_rows(agent)
    else:
        members = (agent,)
    attributed = agent.is_clan_container or bool(agent.followup_agents)
    turn_views, index_busy = _turn_member_views(agent, members)
    sections: list[PagerSection] = []
    for member in members:
        label = (
            member.presented_identity_name or member.agent_name or member.display_name
        )
        # Use the persisted row identity, never the position, name, or reply source.
        # Appending a session member or switching live reply to chat keeps r anchored.
        prefix = f"agent-conversation:{json.dumps(member.identity, default=str)}"
        context = agent_link_context(
            member.effective_workspace_num, member.project_file, member.workspace_dir
        )
        owner = (
            document_owner_from_path(member.workspace_dir)
            if member.workspace_dir
            else None
        )
        suffix = f" · {label}" if attributed else ""
        if member.is_monitor or member.is_gate:
            title = "MONITOR TURN" if member.is_monitor else "GATE TURN"
            view = turn_views[id(member)]
            parts: list[object] = (
                build_monitor_phase(view, panel_level=FoldLevel.FULLY_EXPANDED)
                if member.is_monitor
                else build_gate_phase(view)
            )
            if index_busy and turn_detail_state(view) == "loading":
                parts.append(Text(_INDEX_BUSY_NOTICE, style="italic yellow"))
            sections.append(
                PagerSection(
                    identity=f"{prefix}-output",
                    title=title + suffix,
                    kind="agent",
                    body=Group(*cast(list[RenderableType], parts)),
                    link_anchors=context.anchors,
                    owner=owner,
                )
            )
            continue

        bodies: dict[str, str] = {}
        errors: dict[str, str] = {}
        reply_title = "AGENT REPLY"
        lanes: tuple[ClanDiskSection, ...] = ("prompts", "replies")
        for lane in lanes:
            try:
                snapshot = load_clan_disk_member_snapshot(
                    member, label, frozenset({lane})
                )
            except (OSError, UnicodeError) as exc:
                affected = ("raw_prompt", "prompt") if lane == "prompts" else ("reply",)
                for key in affected:
                    errors[key] = f"Could not load {lane}: {exc}. Press r to retry."
                continue
            for entry in snapshot.prompts:
                key = "raw_prompt" if entry.kind == "AGENT RAW PROMPT" else "prompt"
                bodies[key] = entry.body
            for entry in snapshot.replies:
                bodies["reply"] = entry.body
                if entry.kind == "STEP OUTPUT":
                    reply_title = entry.kind

        for key, title, empty_message in _CONVERSATION_SECTIONS:
            body = bodies.get(key)
            body_renderable: Text | str | None
            if body and key == "raw_prompt":
                body_renderable = _tag_styled_raw_prompt_body(body)
            else:
                body_renderable = body
            sections.append(
                PagerSection(
                    identity=f"{prefix}-{key}",
                    title=(reply_title if key == "reply" else title) + suffix,
                    kind="agent",
                    body=body_renderable
                    if body_renderable
                    else Text(
                        errors.get(key, empty_message),
                        style="italic yellow" if key in errors else "dim italic",
                    ),
                    raw_source=RawSourceSpec(language="markdown")
                    if body_renderable
                    else None,
                    link_anchors=context.anchors,
                    owner=owner,
                )
            )
    return tuple(sections)
