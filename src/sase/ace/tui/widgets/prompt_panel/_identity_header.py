"""Detachable identity header model for prompt-panel documents."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from rich.console import Group, RenderableType
from rich.text import Span, Text

from ...models.agent import Agent, AgentType
from .._agent_list_styling import (
    _AGENT_NAME_ANNOTATION_STYLE,
    _GATE_ROW_STYLE,
    _MONITOR_ROW_STYLE,
    _NAMED_PROC_ROW_STYLE,
    _STEP_TYPE_COLORS,
)
from ._agent_display_agent_session import SESSION_IDENTITY_COLOR
from ._agent_display_header_renderable import AgentHeader, AgentHeaderRenderable
from ._helpers import append_major_section_divider, append_section_heading

if TYPE_CHECKING:
    from sase.core.agent_models import AgentModelSummary

    from ._member_roster import MemberJumpMap

# Must match the light rule in ``append_major_section_divider`` (``_helpers``).
_MAJOR_DIVIDER_RULE = "─" * 50

WORKFLOW_IDENTITY_COLOR = "#AF87D7"
AGENT_FALLBACK_IDENTITY_COLOR = "#87AFFF"
STEP_FALLBACK_IDENTITY_COLOR = "#D7AFFF"

IdentityHeaderSink = Callable[["IdentityHeader | None"], None]
MemberJumpMapSink = Callable[["MemberJumpMap | None", "Text | None"], None]


@dataclass(frozen=True, slots=True)
class IdentityHeader:
    """Identity block split out of a prompt-panel metadata document."""

    kind_label: str
    accent: str
    expanded: AgentHeader
    compact: Text
    model_summary: AgentModelSummary | None = None
    raw_prompt: Text | None = None
    raw_prompt_pending: bool = False

    def with_raw_prompt(self, text: Text) -> IdentityHeader:
        """Return this identity with its full, highlighted raw_prompt attached."""
        raw_prompt = text.copy()
        raw_prompt = raw_prompt[: len(raw_prompt.plain.rstrip("\n"))]
        return replace(
            self,
            raw_prompt=raw_prompt,
            raw_prompt_pending=False,
        )

    def with_raw_prompt_pending(self) -> IdentityHeader:
        """Return this identity marked for an imminent raw_prompt paint."""
        return replace(self, raw_prompt_pending=True)

    def expanded_renderable(self) -> RenderableType:
        """Return the expanded identity fields followed by its raw_prompt, if any."""
        expanded = self.expanded
        if self.raw_prompt is None:
            return expanded
        fields: RenderableType
        if isinstance(expanded, Text):
            fields = expanded.copy()
            fields.rstrip()
        else:
            fields = expanded.without_trailing_blank()
        heading = Text()
        append_section_heading(heading, "AGENT RAW PROMPT")
        # ``Text("")`` renders as exactly one blank row between the two blocks.
        return Group(fields, Text(""), heading, self.raw_prompt)

    def inline_renderable(self) -> RenderableType:
        """Return the kind line plus expanded block for inline documents."""
        kind_line = Text()
        kind_line.append(f"{self.kind_label}\n", style=f"bold {self.accent} underline")
        parts: list[RenderableType] = [kind_line, self.expanded_renderable()]
        if self.raw_prompt is not None:
            divider = Text()
            append_major_section_divider(divider)
            parts.append(divider)
        return Group(*parts)


def identity_kind_for_agent(agent: Agent) -> tuple[str, str]:
    """Return the panel kind label and accent color for ``agent``."""
    if getattr(agent, "_archive_read_only", False):
        from ...models.agent_archive_view import (
            ARCHIVE_IDENTITY_ACCENT,
            ARCHIVE_IDENTITY_KIND,
        )

        return (ARCHIVE_IDENTITY_KIND, ARCHIVE_IDENTITY_ACCENT)
    if agent.is_agent_session_container_row:
        return ("SESSION", SESSION_IDENTITY_COLOR)
    if agent.is_named_proc:
        return ("NAMED PROC", _NAMED_PROC_ROW_STYLE)
    if agent.is_agent_entry:
        return ("AGENT TURN", _AGENT_NAME_ANNOTATION_STYLE)
    if agent.is_gate:
        return ("GATE TURN", _GATE_ROW_STYLE)
    if agent.is_monitor:
        return ("MONITOR TURN", _MONITOR_ROW_STYLE)
    if agent.is_workflow_step_child and agent.step_type:
        return (
            "STEP",
            _STEP_TYPE_COLORS.get(agent.step_type, STEP_FALLBACK_IDENTITY_COLOR),
        )
    if (
        agent.agent_type == AgentType.WORKFLOW
        and not agent.is_workflow_child
        and not agent.appears_as_agent
    ):
        return ("WORKFLOW", WORKFLOW_IDENTITY_COLOR)
    return ("AGENT", AGENT_FALLBACK_IDENTITY_COLOR)


def _find_carrier(content: object) -> AgentHeaderRenderable | None:
    """Return the first document carrier inside ``content``, if any."""
    from ..decks.card_block import is_card_container

    if isinstance(content, AgentHeaderRenderable):
        return content
    if is_card_container(content):
        for child in getattr(content, "renderables", ()):
            found = _find_carrier(child)
            if found is not None:
                return found
        return None
    if isinstance(content, Group):
        for child in content.renderables:
            found = _find_carrier(child)
            if found is not None:
                return found
        return None
    renderable = getattr(content, "renderable", None)
    if renderable is not None and not isinstance(content, (Text, str, bytes)):
        return _find_carrier(renderable)
    return None


def find_identity_header(content: object) -> IdentityHeader | None:
    """Return the identity attached to a prompt-panel document, if any."""
    carrier = _find_carrier(content)
    return carrier.identity_header if carrier is not None else None


def find_member_jump_map(content: object) -> MemberJumpMap | None:
    """Return the jump map carried by a prompt-panel document, if any."""
    carrier = _find_carrier(content)
    return carrier.member_jump_map if carrier is not None else None


def find_member_roster(content: object) -> Text | None:
    """Return the detached roster text carried by a document, if any."""
    carrier = _find_carrier(content)
    return carrier.member_roster if carrier is not None else None


def shift_document_ranges[T](
    ranges: Iterable[tuple[int, int, T]],
    removed_chars: int,
) -> tuple[tuple[int, int, T], ...]:
    """Move ranges back by the count ``strip_leading_document_chrome`` returned."""
    return tuple(
        (max(0, start - removed_chars), max(0, end - removed_chars), item)
        for start, end, item in ranges
    )


def strip_leading_document_chrome(text: Text) -> tuple[Text, int]:
    """Strip blank lines plus one light divider from the body start."""
    plain = text.plain
    pos = 0
    total = len(plain)
    while pos < total and plain[pos] == "\n":
        pos += 1
    if plain.startswith(_MAJOR_DIVIDER_RULE, pos):
        pos += len(_MAJOR_DIVIDER_RULE)
        while pos < total and plain[pos] == "\n":
            pos += 1
    if not pos:
        return text, 0
    stripped = Text(plain[pos:], end=text.end)
    for span in text.spans:
        if span.end <= pos:
            continue
        stripped.spans.append(
            Span(max(span.start, pos) - pos, span.end - pos, span.style)
        )
    return stripped, pos


__all__ = [
    "AGENT_FALLBACK_IDENTITY_COLOR",
    "STEP_FALLBACK_IDENTITY_COLOR",
    "WORKFLOW_IDENTITY_COLOR",
    "IdentityHeader",
    "IdentityHeaderSink",
    "MemberJumpMapSink",
    "find_identity_header",
    "find_member_jump_map",
    "find_member_roster",
    "identity_kind_for_agent",
    "shift_document_ranges",
    "strip_leading_document_chrome",
]
