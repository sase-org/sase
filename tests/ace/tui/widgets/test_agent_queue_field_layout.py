"""Layout and wording of the ``Queue:`` field across every state."""

from __future__ import annotations

from io import StringIO
from itertools import product

import pytest
from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from sase.ace.tui.widgets.prompt_panel._agent_display_clan import (
    build_clan_detail_text,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_header_renderable import (
    AgentHeaderRenderable,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_parts import build_header_text
from sase.ace.tui.widgets.prompt_panel._agent_queue_field import build_queue_section
from tests.ace.tui.widgets._agent_queue_field_helpers import (
    QUEUE_NOW,
    QUEUE_REQUESTED,
    QUEUE_SETTINGS,
    charged_agent,
    clan_member,
    pin_queue_clock,  # noqa: F401 (registers the autouse fixture)
    queue_clan,
    queue_waiter,
    scaled_waiter,
)


def _rendered(renderable: object, width: int) -> list[str]:
    stream = StringIO()
    Console(file=stream, width=width, color_system=None).print(renderable, end="")
    return [line.rstrip() for line in stream.getvalue().splitlines()]


@pytest.mark.parametrize("width", [56, 110])
@pytest.mark.parametrize("detached", [False, True])
@pytest.mark.parametrize("kind", ["agent", "share", "role", "clan"])
def test_long_text_wraps_under_the_value_column(
    width: int, detached: bool, kind: str
) -> None:
    if kind != "clan":
        header, _ = build_header_text(
            queue_waiter()
            if kind == "agent"
            else charged_agent(
                "holding",
                capacity_charged=4.0,
                queue_weight=4.0,
                queue_weight_explicit=True,
                queue_capacity_multiplier=0.75,
                queue_capacity_role="worker",
            )
            if kind == "role"
            else scaled_waiter(0.1, queue_weight=5.0, runner_admission_limit=5.0),
            cheap=True,
            detach_identity=detached,
        )
    else:
        members = [
            clan_member(
                str(index),
                queue_capacity=index + 1 if index < 14 else None,
                queue_capacity_explicit=index < 14,
            )
            for index in range(16)
        ]
        header = build_clan_detail_text(
            queue_clan(*members), now=QUEUE_NOW, detach_identity=detached
        )
    assert isinstance(header, AgentHeaderRenderable)
    shown: object = header
    if detached:
        assert header.identity_header is not None
        shown = header.identity_header.expanded
    lines = _rendered(shown, width)
    start = next(i for i, line in enumerate(lines) if line.startswith("Queue: "))
    block = [lines[start]]
    for line in lines[start + 1 :]:
        if not line.startswith("       "):
            break
        block.append(line)
    assert all(cell_len(line) <= width for line in block)
    rows = {"share": (5, 3), "role": (3, 1)}.get(kind, (3, 2))
    assert len(block) == rows[0 if width == 56 else 1]
    assert all(line[7] != " " for line in block[1:])


def test_no_state_repeats_the_label_or_brings_back_the_old_words() -> None:
    statuses = [
        "RUNNING",
        "QUEUED",
        "WAITING",
        "STARTING",
        "QUESTION",
        "DONE",
        "FAILED",
    ]
    states = [None, "holding", "riding_claim", "waiting", "not_holding", "unknown"]
    reasons = [None, "no_entry", "unavailable", "queued", "done", "pending_gate"]
    old = ("Weight:", "Capacity:", "[capacity]", "accounting", "(queued)", "None")
    for status, state, reason in product(statuses, states, reasons):
        header, _ = build_header_text(
            charged_agent(
                state,
                status=status,
                capacity_reason=reason,
                capacity_charged=4.0,
                slot_requested_at=QUEUE_REQUESTED,
                **QUEUE_SETTINGS,
            ),
            cheap=True,
        )
        assert header.plain.count("Queue:") <= 1, (status, state, reason)
        assert not any(word in header.plain for word in old), (status, state, reason)


def test_the_logical_text_is_what_the_responsive_form_draws() -> None:
    section = build_queue_section(queue_waiter())
    assert section is not None
    assert isinstance(section.logical_text, Text)
    assert _rendered(section, 200) == section.logical_text.plain.splitlines()


def test_one_blank_row_separates_the_fields_from_the_raw_prompt() -> None:
    header, _ = build_header_text(queue_waiter(), cheap=True, detach_identity=True)
    assert isinstance(header, AgentHeaderRenderable)
    assert header.identity_header is not None
    identity = header.identity_header.with_raw_prompt(Text("do the work"))
    lines = _rendered(identity.expanded_renderable(), 110)
    heading = lines.index("AGENT RAW PROMPT")
    assert lines[heading - 1] == ""
    assert lines[heading - 2].startswith("Timestamps: ")
