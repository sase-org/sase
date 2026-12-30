"""Session-container responsive sections and PENDING GATE callout (sase-21n.2)."""

from __future__ import annotations

from datetime import datetime

import pytest
from rich.text import Text

from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_associated_plan import PlanDecisionSheetSnapshot
from sase.ace.tui.models.fold_scale import AGENT_SESSION_FOLD_SCALE
from sase.ace.tui.models.fold_state import FoldLevel
from sase.ace.tui.widgets.prompt_panel._agent_bead_touches import (
    BEAD_TOUCHES_SECTION_ID,
)
from sase.ace.tui.widgets.prompt_panel._agent_context import (
    append_agent_context_section,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_header import (
    AgentHeaderRenderable,
    build_header_text,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_state import DetailHeaderSummary
from sase.ace.tui.widgets.prompt_panel._agent_pending_gate import (
    PENDING_GATE_SECTION_ID,
    append_pending_gate_callout,
    pending_custom_gate_turns,
)
from sase.ace.tui.widgets.prompt_panel._agent_plan_section import (
    ResponsivePlanSection,
)
from sase.ace.tui.widgets.prompt_panel._section_navigation import (
    SECTION_FOLD_ONLY_META_KEY,
    SECTION_MARKER_META_KEY,
)
from sase.sdd.plan_display import PLAN_FIELD_LABEL_WIDTH
from tests._sync_io_guard import forbid_sync_file_io
from tests.ace.tui.widgets._agent_bead_touch_rows_shared import make_bead_touch_entry
from tests.ace.tui.widgets._agent_context_helpers import (
    bead_section,
    fold_only_section_marker_ids,
    pin_context_timezone,
    plan_section,
    section_marker_ids,
)
from tests.ace.tui.widgets._agent_display_helpers import make_agent
from tests.ace.tui.widgets._agent_display_plan_helpers import (
    plan_summary as _plan_summary,
    reconstruct_word_wrapped_field,
    render_header,
    rendered_goal_lines,
)

_ZERO_IO_TARGETS = (
    "os.stat",
    "os.lstat",
    "pathlib.Path.stat",
    "pathlib.Path.open",
    "pathlib.Path.exists",
    "builtins.open",
)


@pytest.fixture(autouse=True)
def _pin_timezone(monkeypatch: pytest.MonkeyPatch) -> None:
    pin_context_timezone(monkeypatch)


_STARTED = datetime(2026, 7, 18, 12, 0, 0)
_DECISION_SHEET = {
    "rows": [
        {
            "id": "size",
            "kind": "choice",
            "value": "medium",
            "choices": [{"key": "small"}, {"key": "medium"}],
        }
    ]
}


def _touch_entries() -> tuple[object, ...]:
    return (
        make_bead_touch_entry(
            "sase-21n",
            "2026-07-18T16:41:02+00:00",
            verbs={"created": 1},
            title="session presentation",
        ),
    )


def _session_root(*members: Agent) -> Agent:
    root = make_agent(
        agent_name="alpha",
        agent_session="alpha",
        agent_session_role="root",
        plan_chain_root=True,
        status="DONE",
        raw_suffix="20260718120000",
        start_time=_STARTED,
        stop_time=_STARTED,
    )
    root.followup_agents = list(members)
    for member in members:
        member.agent_session_container = root
        member.parent_timestamp = "20260718120000"
    assert root.is_agent_session_container_row is True
    return root


def _gate_turn(
    *,
    kind: str,
    state: str = "pending",
    suffix: str = "20260718120100",
    label: str = "Approve sudo",
    reason: str = "needs root",
    settled: bool = False,
) -> Agent:
    return make_agent(
        agent_name=f"alpha--{kind}",
        agent_session="alpha",
        agent_session_role="gate",
        role_suffix="--gate",
        gate_id=f"gate-{kind}-{suffix}",
        gate_kind=kind,
        gate_state=state,
        gate_label=label,
        gate_reason=reason,
        raw_suffix=suffix,
        start_time=_STARTED,
        stop_time=_STARTED if settled else None,
        status="SUDO" if kind == "sudo" else "GATE",
    )


def _append_session_context(
    *,
    fold_level: FoldLevel = FoldLevel.EXPANDED,
    ready_lanes: frozenset[str] | None = None,
) -> tuple[Text, dict[str, tuple[int, int]], ResponsivePlanSection]:
    text = Text()
    ranges: dict[str, tuple[int, int]] = {}
    plan = plan_section()
    plan.decision_sheet = PlanDecisionSheetSnapshot(
        sheet=_DECISION_SHEET,
        decided_by="reviewer",
        decided_via="tui",
    )
    append_agent_context_section(
        text,
        plan_section=plan,
        bead_section=bead_section(),
        bead_touch_entries=_touch_entries(),
        fold_level=fold_level,
        section_fold_overrides={},
        responsive_ranges=ranges,
        ready_lanes=ready_lanes,
    )
    return text, ranges, plan


def test_session_container_keeps_responsive_ranges_when_expanded() -> None:
    text, ranges, plan = _append_session_context()

    assert set(ranges) >= {"PLAN", "BEAD", BEAD_TOUCHES_SECTION_ID}
    assert plan.include_header is False
    plan_start, plan_end = ranges["PLAN"]
    plan_body = text[plan_start:plan_end].plain
    assert "▸ PLAN" not in plan_body
    assert "Title:" in plan_body
    bead_start, bead_end = ranges["BEAD"]
    assert "Phase Title:" in text[bead_start:bead_end].plain
    touch_start, touch_end = ranges[BEAD_TOUCHES_SECTION_ID]
    assert "sase-21n" in text[touch_start:touch_end].plain
    ids = section_marker_ids(text)
    assert ids[0] == "sase-context"
    assert "plan" in ids
    assert fold_only_section_marker_ids(text) == ids[1:]


def test_session_container_omits_responsive_ranges_when_collapsed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.ace.tui.widgets.prompt_panel._agent_display_agent_session"
        ".effective_agent_session_fold_level",
        lambda *_args, **_kwargs: FoldLevel.COLLAPSED,
    )
    text, ranges, plan = _append_session_context(fold_level=FoldLevel.COLLAPSED)

    assert ranges == {}
    assert plan.include_header is True
    assert "Title:" not in text.plain
    assert "Phase Title:" not in text.plain
    assert "sase-21n" not in text.plain
    assert "plan" in section_marker_ids(text)


def test_session_container_skips_responsive_plan_while_resolving() -> None:
    text, ranges, plan = _append_session_context(ready_lanes=frozenset())

    assert "resolving…" in text.plain
    assert "PLAN" not in ranges
    assert "BEAD" not in ranges
    assert plan.include_header is True


def test_session_container_plan_goal_wraps_and_indents_decisions() -> None:
    goal = " ".join(f"outcome{index}" for index in range(40))
    root = _session_root(
        make_agent(
            agent_name="alpha--code",
            agent_session="alpha",
            agent_session_role="code",
            raw_suffix="20260718120200",
            status="DONE",
        )
    )
    header, _ = build_header_text(
        root,
        cheap=True,
        lane_fold_level=FoldLevel.EXPANDED,
        summary=DetailHeaderSummary(
            associated_plan=_plan_summary(goal=goal),
            phase_bead=bead_section().summary,
            bead_touch_entries=_touch_entries(),
            plan_decision_sheet=PlanDecisionSheetSnapshot(
                sheet=_DECISION_SHEET,
                decided_by="reviewer",
                decided_via="tui",
            ),
        ),
    )

    assert isinstance(header, AgentHeaderRenderable)
    plan_sections = [
        section
        for _start, _end, section in header._sections
        if isinstance(section, ResponsivePlanSection)
    ]
    assert plan_sections
    assert plan_sections[0].include_header is False
    narrow = rendered_goal_lines(header, width=32)
    assert reconstruct_word_wrapped_field(narrow) == goal
    assert all(line.startswith(" " * PLAN_FIELD_LABEL_WIDTH) for line in narrow[1:])
    rendered = render_header(header, width=80)
    decision_line = next(line for line in rendered if "decided by reviewer" in line)
    assert decision_line.startswith("  ")
    size_line = next(line for line in rendered if "size = medium" in line)
    assert size_line.startswith("  ")
    artifacts_at = header.plain.index("ARTIFACTS")
    heading_line_start = header.plain.rfind("\n", 0, artifacts_at) + 1
    assert heading_line_start > 0
    assert header.plain[heading_line_start:artifacts_at].endswith(" ")
    assert "size = medium" in header.plain[:heading_line_start]
    assert header.plain.index("size = medium") < artifacts_at


def test_session_container_keeps_secondary_lanes_expanded_by_default() -> None:
    assert AGENT_SESSION_FOLD_SCALE[0] is FoldLevel.EXPANDED
    text, ranges, _plan = _append_session_context()

    assert "PLAN" in ranges
    assert "Title:" in text.plain
    assert "sase-21n" in text.plain
    assert "Phase Title:" in text.plain


def test_pending_custom_gate_turns_are_custom_only() -> None:
    custom = _gate_turn(kind="custom", suffix="20260718120100")
    sudo = _gate_turn(kind="sudo", suffix="20260718120110", label="Install rustc")
    launch = _gate_turn(kind="launch", suffix="20260718120120", label="Launch coder")
    question = _gate_turn(kind="question", suffix="20260718120130", label="Ask")
    plan = _gate_turn(kind="plan", suffix="20260718120140", label="Approve tale")
    epic = _gate_turn(kind="epic_plan", suffix="20260718120150", label="Approve epic")
    settled = _gate_turn(kind="custom", suffix="20260718120160", settled=True)
    root = _session_root(custom, sudo, launch, question, plan, epic, settled)

    with forbid_sync_file_io(
        *_ZERO_IO_TARGETS,
        reason="pending custom-gate filter is zero I/O",
    ):
        turns = pending_custom_gate_turns(root)

    assert [turn.gate_kind for turn in turns] == ["custom", "sudo", "launch"]
    assert pending_custom_gate_turns(custom) == ()


def test_pending_gate_callout_renders_ahead_of_sase_context_without_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # UI workers normally warm the project labels before the header renders.
    monkeypatch.setattr(
        "sase._project_display_labels.cached_project_display_snapshot",
        lambda projects_root=None: {},
    )
    gate = _gate_turn(kind="sudo")
    root = _session_root(gate)

    with forbid_sync_file_io(
        *_ZERO_IO_TARGETS,
        reason="pending-gate callout ahead of SASE CONTEXT is zero I/O",
    ):
        header, _ = build_header_text(
            root,
            cheap=True,
            lane_fold_level=FoldLevel.EXPANDED,
            summary=DetailHeaderSummary(associated_plan=_plan_summary()),
        )

    plain = header.plain
    assert "PENDING GATE" in plain
    assert "Approve sudo" in plain
    assert "sudo" in plain
    assert "pending" in plain
    assert "needs root" in plain
    assert plain.index("PENDING GATE") < plain.index("SASE CONTEXT")
    assert PENDING_GATE_SECTION_ID in section_marker_ids(header)


def test_pending_gate_callout_disappears_once_the_gate_settles() -> None:
    root = _session_root(_gate_turn(kind="custom", settled=True))
    header, _ = build_header_text(
        root,
        cheap=True,
        lane_fold_level=FoldLevel.EXPANDED,
        summary=DetailHeaderSummary(associated_plan=_plan_summary()),
    )

    assert "PENDING GATE" not in header.plain


def test_pending_gate_callout_is_zero_io_and_fold_aware() -> None:
    text = Text()
    turns = (_gate_turn(kind="custom"),)
    with forbid_sync_file_io(
        *_ZERO_IO_TARGETS,
        reason="pending-gate callout append is zero I/O",
    ):
        append_pending_gate_callout(text, turns, fold_level=FoldLevel.EXPANDED)

    assert "PENDING GATE" in text.plain
    assert PENDING_GATE_SECTION_ID in section_marker_ids(text)
    assert any(
        getattr(span.style, "meta", {}).get(SECTION_MARKER_META_KEY)
        == PENDING_GATE_SECTION_ID
        and not getattr(span.style, "meta", {}).get(SECTION_FOLD_ONLY_META_KEY)
        for span in text.spans
    )
