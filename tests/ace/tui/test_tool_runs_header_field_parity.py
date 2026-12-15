"""Chip/field parity for the expanded ``Tool runs`` header field.

The collapsed ⚒ chip and the expanded ``Tool runs:`` field must render
each run through one formatter, so expanding the header never hides a fact
the chip shows (``^fix-sase-tool-typ-runtime``: the field used to drop the
typical runtime). Every entry is the chip text plus `` · {short_id}{suffix}``.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

import pytest
from rich.text import Text

from sase.ace.tui.tool_runs.header_chip import (
    AMBER_STYLE,
    FAILURE_STYLE,
    LIVE_STYLE,
    header_chip_for_node,
    tool_runs_field_entries,
)
from sase.core.tool_run import ToolRunBrief, ToolRunGlance
from sase.tool.view_vocabulary import format_settled_ts, style_for_bucket
from tests.ace.tui._tool_runs_header_fixtures import (
    NOW,
    make_brief,
    make_glance,
    make_node,
    make_summary,
    make_waiting_admission,
)

_RUN_ID = "6cbe7e43" + "a" * 24
_SHORT_ID = "6cbe7e43"
_TEST_RUN_ID = "81ef0cb1" + "b" * 24


@dataclass(frozen=True)
class _Case:
    """One run state rendered by both header states."""

    glances: tuple[ToolRunGlance, ...] = ()
    briefs: tuple[ToolRunBrief, ...] = ()
    summary_live: tuple[ToolRunGlance, ...] = ()
    fragments: tuple[str, ...] = ()


def _live(**over: Any) -> _Case:
    fragments = tuple(over.pop("fragments", ()))
    return _Case(glances=(make_glance(_RUN_ID, **over),), fragments=fragments)


def _settled(bucket: str, **over: Any) -> _Case:
    fragments = tuple(over.pop("fragments", ()))
    return _Case(
        briefs=(make_brief(_RUN_ID, bucket=bucket, **over),), fragments=fragments
    )


_PARITY_CASES: dict[str, _Case] = {
    "live_stage_typ": _live(
        stage="test (scoped)",
        stages_done=20,
        stages_expected=21,
        created_ts=1344,
        typical_ms=1_260_000,
        fragments=("test (scoped) 21/21", "10m56s / typ 21m00s"),
    ),
    "live_no_typ": _live(typical_ms=None, fragments=("7/11", "16m40s")),
    "live_no_stage_counts": _live(
        stages_done=0, stages_expected=None, typical_ms=1_260_000, fragments=("16m",)
    ),
    "live_amber_past_typ": _live(typical_ms=240_000, fragments=("/ typ 4m00s",)),
    "starting": _live(state="created", fragments=("starting",)),
    "stopping": _live(stop_requested=True, fragments=("stopping",)),
    "silent": _live(last_activity_ts=500, fragments=("silent 25m",)),
    "silent_with_stage": _live(
        last_activity_ts=500, stage="lint", fragments=("lint · silent 25m",)
    ),
    "waiting": _live(
        last_activity_ts=500,
        admission=make_waiting_admission(2),
        fragments=("waiting for check (2 ahead)",),
    ),
    "settled_pass": _settled("pass", fragments=("✓ 4m01s",)),
    "settled_new_failures": _settled(
        "new_failures", new=3, known=1, fragments=("✗ 3 NEW · 1 KNOWN · 4m01s",)
    ),
    "settled_known_only": _settled(
        "known_only", known=2, fragments=("≈ known only · 2 KNOWN · 4m01s",)
    ),
    "settled_undetermined": _settled(
        "undetermined", unknown=2, fragments=("? 2 UNKNOWN · 4m01s",)
    ),
    "settled_untriaged": _settled(
        "undetermined", reasons=("not_triaged",), fragments=("? untriaged",)
    ),
    "settled_killed_signal": _settled(
        "killed", terminal_cause="signal", fragments=("killed at 4m01s · signal",)
    ),
    "settled_killed_timeout": _settled(
        "killed", terminal_cause="timeout", fragments=("timed out at 4m01s",)
    ),
    "settled_stopped": _settled(
        "stopped", terminal_cause="stop_requested", fragments=("stopped at 4m01s",)
    ),
    "settled_lost": _settled(
        "lost", terminal_cause="wrapper_lost", fragments=("lost · wrapper_lost",)
    ),
}


def _render_both(
    case: _Case, agent: object | None = None
) -> tuple[tuple[str, str, str], Any]:
    agent = agent if agent is not None else make_node()
    summary = (
        make_summary(case.briefs, case.summary_live)
        if case.briefs or case.summary_live
        else None
    )
    chip = header_chip_for_node(agent, summary, snapshot_runs=case.glances, now_ts=NOW)
    entries = tool_runs_field_entries(
        agent, summary, snapshot_runs=case.glances, now_ts=NOW
    )
    assert chip is not None
    assert len(entries) == 1, entries
    return chip, entries[0]


@pytest.mark.parametrize("name", sorted(_PARITY_CASES))
def test_field_entry_is_chip_text_plus_short_id(name: str) -> None:
    case = _PARITY_CASES[name]
    (chip_text, chip_style, chip_run_id), entry = _render_both(case)

    assert entry.text == f"{chip_text} · {_SHORT_ID}", (name, entry.text)
    assert entry.body == chip_text
    assert entry.tail == f" · {_SHORT_ID}"
    assert entry.style == chip_style, (name, entry.style, chip_style)
    assert entry.run_id == chip_run_id == _RUN_ID
    for fragment in case.fragments:
        assert fragment in entry.text, (name, fragment, entry.text)


def test_live_entry_shows_typ_only_when_typical_is_known() -> None:
    _chip, with_typ = _render_both(_live(typical_ms=1_260_000))
    _chip, without_typ = _render_both(_live(typical_ms=None))

    assert "/ typ 21m00s" in with_typ.text, with_typ.text
    assert "typ" not in without_typ.text, without_typ.text


def test_live_entry_turns_amber_past_typical_and_says_why() -> None:
    _chip, under = _render_both(_live(created_ts=1900, typical_ms=240_000))
    _chip, over = _render_both(_live(created_ts=1000, typical_ms=240_000))

    assert under.style == LIVE_STYLE
    assert over.style == AMBER_STYLE
    assert "16m40s / typ 4m00s" in over.text, over.text


def test_waiting_run_is_never_silent_in_either_header_state() -> None:
    case = _live(last_activity_ts=500, admission=make_waiting_admission(2))
    (chip_text, chip_style, _run_id), entry = _render_both(case)
    waiting_color = style_for_bucket("waiting").color

    for text in (chip_text, entry.text):
        assert "waiting for check (2 ahead)" in text, text
        assert "silent" not in text, text
    assert chip_style == entry.style == waiting_color
    assert entry.style != FAILURE_STYLE


def test_summary_only_live_run_renders_in_both_header_states() -> None:
    case = _Case(summary_live=(make_glance(_RUN_ID, typical_ms=1_260_000),))
    (chip_text, _style, chip_run_id), entry = _render_both(case)

    assert chip_run_id == entry.run_id == _RUN_ID
    assert entry.text == f"{chip_text} · {_SHORT_ID}"
    assert "/ typ 21m00s" in entry.text, entry.text


def test_overlay_wins_over_summary_live_for_the_same_run() -> None:
    stale = make_glance(_RUN_ID, stages_done=1, stages_expected=11)
    fresh = make_glance(_RUN_ID, stages_done=6, stages_expected=11)
    case = _Case(glances=(fresh,), summary_live=(stale,))
    (chip_text, _style, _run_id), entry = _render_both(case)

    assert "7/11" in chip_text, chip_text
    assert "7/11" in entry.text, entry.text
    assert "2/11" not in entry.text, entry.text


def test_settled_entries_carry_duration_and_finish_time() -> None:
    _chip, entry = _render_both(_settled("pass", duration_ms=241_000, settled_ts=1500))

    assert entry.text == f"⚒ check ✓ 4m01s · {format_settled_ts(1500)} · {_SHORT_ID}"


def test_silent_run_with_stage_names_the_stage_in_both_states() -> None:
    case = _live(last_activity_ts=500, stage="lint")
    (chip_text, chip_style, _run_id), entry = _render_both(case)

    assert chip_text == "⚒⚠ check · lint · silent 25m", chip_text
    assert entry.text == f"⚒⚠ check · lint · silent 25m · {_SHORT_ID}"
    assert chip_style == entry.style == FAILURE_STYLE


@pytest.mark.parametrize(
    ("owner_kind", "owner_id", "suffix"),
    [
        ("monitor", "m1", " → monitor m1"),
        ("proc", "cwp3j0h4pty4", " → proc cwp3j0h4pty4"),
    ],
)
def test_handoff_suffix_follows_the_short_id(
    owner_kind: str, owner_id: str, suffix: str
) -> None:
    live = _live(owner_kind=owner_kind, owner_id=owner_id)
    settled = _settled("pass", owner_kind=owner_kind, owner_id=owner_id)
    for case in (live, settled):
        (chip_text, _style, _run_id), entry = _render_both(case)
        assert entry.text == f"{chip_text} · {_SHORT_ID}{suffix}", entry.text
        assert entry.tail == f" · {_SHORT_ID}{suffix}"


def test_owner_node_entries_name_the_starter() -> None:
    agent = make_node("starter", is_monitor=True, monitor_id="m1")
    case = _Case(
        glances=(
            make_glance(_RUN_ID, agent="starter", owner_kind="monitor", owner_id="m1"),
        )
    )
    (chip_text, _style, _run_id), entry = _render_both(case, agent)

    assert entry.text == f"{chip_text} · {_SHORT_ID} · starter", entry.text


def _expanded_text(monkeypatch: pytest.MonkeyPatch, summary: Any) -> Text:
    import sase.ace.tui.tool_runs.header_chip as header_chip_module
    import sase.ace.tui.tool_runs.snapshot as snapshot_module
    from sase.ace.tui.widgets.prompt_panel._agent_display_header_metadata import (
        append_agent_metadata_fields,
    )
    from sase.ace.tui.widgets.prompt_panel._agent_display_state import (
        DetailHeaderSummary,
    )
    from tests.ace.tui.widgets._agent_display_helpers import make_agent

    monkeypatch.setattr(header_chip_module, "time", SimpleNamespace(time=lambda: NOW))
    monkeypatch.setattr(snapshot_module, "get_snapshot", lambda: None)
    text = Text()
    append_agent_metadata_fields(
        text,
        make_agent(agent_name="0t9--code"),
        cheap=True,
        hint_state=None,
        summary=DetailHeaderSummary(tool_run_summary=summary),
        agent_status_buckets=None,
        cached_bead_display=lambda _agent: None,
    )
    return text


def test_expanded_field_renders_reported_case_and_one_line_per_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = make_glance(
        _RUN_ID,
        stage="test (scoped)",
        stages_done=20,
        stages_expected=21,
        created_ts=1344,
        typical_ms=1_260_000,
        owner_kind="proc",
        owner_id="cwp3j0h4pty4",
    )
    settled = make_brief(_TEST_RUN_ID, label="test", bucket="pass")
    text = _expanded_text(monkeypatch, make_summary((settled,), (live,)))
    lines = text.plain.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Tool runs: "))

    assert lines[start] == (
        "Tool runs: ⚒ check · test (scoped) 21/21 · 10m56s / typ 21m00s"
        " · 6cbe7e43 → proc cwp3j0h4pty4"
    )
    assert lines[start + 1] == (
        f"           ⚒ test ✓ 4m01s · {format_settled_ts(1500)} · 81ef0cb1"
    )

    plain = text.plain
    body_start = plain.index("⚒ check")
    tail_start = plain.index(" · 6cbe7e43")
    styles = {
        (span.start, span.end): str(span.style)
        for span in text.spans
        if span.start in (body_start, tail_start)
    }
    assert styles[(body_start, tail_start)] == LIVE_STYLE
    assert styles[(tail_start, plain.index("\n", tail_start))] == "dim"


def test_single_label_field_stays_on_one_line(monkeypatch: pytest.MonkeyPatch) -> None:
    text = _expanded_text(
        monkeypatch, make_summary((make_brief(_RUN_ID, bucket="pass"),))
    )
    lines = text.plain.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("Tool runs: "))

    assert lines[start].endswith(f" · {_SHORT_ID}"), lines[start]
    assert not lines[start + 1].startswith(" " * len("Tool runs: ")), lines
