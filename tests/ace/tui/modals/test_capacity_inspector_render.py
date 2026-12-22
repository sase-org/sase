"""Tests for pure capacity inspector text renderers."""

from __future__ import annotations

from types import SimpleNamespace

from rich.cells import cell_len
from rich.text import Text

from sase.ace.tui.modals._capacity_inspector_columns import CapacityColumnPlan
from sase.ace.tui.modals._capacity_inspector_render import (
    empty_charged_message,
    middle_truncate,
    render_capacity_row,
    render_detail,
    render_facts,
    render_gauge,
    render_section_header,
    render_verdict,
)
from sase.core.runner_slots import capacity_view
from sase.project_display_names import ProjectDisplaySnapshot
from tests._runner_slots_helpers import _record
from tests.ace.tui.visual._capacity_inspector_fixtures import (
    busy_report,
    over_limit_report,
)
from tests.test_machine_capacity_report import (
    _report_from_records,
    _screenshot_records,
)


def _plan(width: int, *, mark_width: int = 4) -> CapacityColumnPlan:
    age_width = 8
    name_width = 24 if width >= 96 else 18
    model_width = 18 if width >= 96 else 14
    note_width = max(0, width - mark_width - 6 - age_width - name_width - model_width)
    return CapacityColumnPlan(
        width=width,
        mark_width=mark_width,
        name_width=name_width,
        model_width=model_width,
        note_width=note_width,
        age_width=age_width,
        show_effort=width >= 96,
    )


def test_middle_truncation_preserves_name_head_and_tail_by_cell_width() -> None:
    value = "bob-cli-an.6.6.6.5.6.5.5.6.6.6.6.6.land"
    rendered = middle_truncate(value, 24)

    assert rendered.startswith("bob-cli-an")
    assert rendered.endswith(".6.6.6.land")
    assert "…" in rendered


def test_capacity_row_keeps_model_role_column_at_every_width() -> None:
    model_role = Text("opus@xhigh", style="green")
    wide = render_capacity_row(
        plan=_plan(110),
        mark="▰2",
        name="alpha-with-a-long-name",
        model_role=model_role,
        note="explicit weight",
        age="3h12m",
    )
    narrow = render_capacity_row(
        plan=_plan(80),
        mark="▰2",
        name="alpha-with-a-long-name",
        model_role=Text("opus", style="green"),
        note="explicit weight",
        age="3h12m",
    )

    assert "opus@xhigh" in wide.plain
    assert "opus" in narrow.plain
    assert "explicit weight" in narrow.plain
    assert cell_len(wide.plain) == 110
    assert cell_len(narrow.plain) == 80


def test_gauge_highlight_colors_the_selected_owner_span() -> None:
    report = _report_from_records(_screenshot_records())
    view = capacity_view(report, running_nodes=6)

    gauge = render_gauge(
        view,
        width=36,
        highlighted_owner=0,
        dark=True,
        accent="#ABCDEF",
    )

    assert "█" in gauge.plain
    assert any("ABCDEF" in str(span.style).upper() for span in gauge.spans)


def test_section_header_fills_rule_and_right_aligns_summary() -> None:
    rendered = render_section_header("Using capacity", "8 units · 7 agents", width=80)

    assert rendered.plain.startswith("USING CAPACITY")
    assert "─" in rendered.plain
    assert rendered.plain.endswith("8 units · 7 agents")
    assert len(rendered.plain) == 80


def test_capacity_rows_align_kind_and_age_across_name_lengths() -> None:
    plan = _plan(110)
    short = render_capacity_row(
        plan=plan,
        mark="▰1",
        name="short",
        model_role=Text("worker-kind", style="cyan"),
        note="n",
        age="3h12m",
    )
    long = render_capacity_row(
        plan=plan,
        mark="▰1",
        name="much-longer-worker-name",
        model_role=Text("worker-kind", style="cyan"),
        note="explicit weight",
        age="50m",
    )

    assert short.plain.index("worker-kind") == long.plain.index("worker-kind")
    assert cell_len(short.plain) == 110
    assert cell_len(long.plain) == 110
    assert short.plain.endswith("3h12m")
    assert long.plain.endswith("50m")
    assert short.plain.index("worker-kind") > short.plain.index("short") + len("short")

    narrow_plan = _plan(80)
    narrow_short = render_capacity_row(
        plan=narrow_plan,
        mark="▰1",
        name="short",
        model_role=Text("worker-kind", style="cyan"),
        note="explicit weight",
        age="3h12m",
    )
    narrow_long = render_capacity_row(
        plan=narrow_plan,
        mark="▰1",
        name="much-longer-worker-name",
        model_role=Text("worker-kind", style="cyan"),
        note="explicit weight",
        age="50m",
    )
    assert "worker-kind" in narrow_short.plain
    assert cell_len(narrow_short.plain) == 80
    assert cell_len(narrow_long.plain) == 80
    assert narrow_short.plain.endswith("3h12m")
    assert narrow_long.plain.endswith("50m")


def test_capacity_row_fits_unicode_cell_widths() -> None:
    rendered = render_capacity_row(
        plan=_plan(110),
        mark="▰2",
        name="α" * 24,
        model_role=Text("worker", style="cyan"),
        note="inherited",
        age="18m",
    )

    assert cell_len(rendered.plain) <= 110
    assert "worker" in rendered.plain
    assert rendered.plain.endswith("18m")
    assert any("cyan" in str(span.style) for span in rendered.spans)


def test_busy_facts_count_zero_weight_claims_and_riders() -> None:
    view = capacity_view(busy_report(), running_nodes=9)
    facts = render_facts(view)
    wrapped = render_facts(view, width=40)

    assert "9 running · 8 charged · 2 at 0" in facts.plain
    assert "9 running · 8 charged · 2 at 0" in wrapped.plain
    assert "\n" in wrapped.plain


def test_facts_split_monitoring_and_wrap_at_narrow_width() -> None:
    def facts(monitoring: int | None, **kwargs: int) -> str:
        view = capacity_view(
            busy_report(), running_nodes=3, monitoring_nodes=monitoring
        )
        return render_facts(view, **kwargs).plain

    assert "3 running · 8 monitoring · 8 charged · 2 at 0" in facts(8)
    assert facts(0) == facts(None)
    assert "3 running · 8 charged · 2 at 0" in facts(0)
    assert facts(8, width=60).splitlines()[1] == (
        "3 running · 8 monitoring · 8 charged · 2 at 0"
    )
    provenance_only = capacity_view(busy_report())
    assert "running" not in render_facts(provenance_only).plain


def test_over_verdict_renders_title_and_detail_once() -> None:
    view = capacity_view(over_limit_report(), running_nodes=6)
    rendered = render_verdict(view)

    assert view.verdict is not None
    assert rendered.plain.count(view.verdict.title) == 1
    if view.verdict.detail:
        assert rendered.plain.count(view.verdict.detail) == 1
    if view.over_limit_note:
        assert view.over_limit_note not in rendered.plain


def test_empty_charged_message_is_unknown_when_accounting_is_invalid() -> None:
    valid = SimpleNamespace(admission_blocked=False, limit=8)
    blocked = SimpleNamespace(admission_blocked=True, limit=8)

    assert "all 8 units are free" in empty_charged_message(valid)
    assert empty_charged_message(blocked) == (
        "No known charged claims — free capacity is unknown"
    )


def test_rider_detail_uses_human_project_label_not_raw_key() -> None:
    parent = _record("/sess", run_started=True, agent_session="s1")
    child = _record("/sess2", run_started=True, agent_session="s1")
    view = capacity_view(_report_from_records([parent, child]))
    (rider,) = view.riders
    assert rider.project_key == "proj"

    rendered = render_detail(
        view=view,
        target_kind="rider",
        row=rider,
        group=None,
        snapshot=ProjectDisplaySnapshot({"proj": "Widgets"}),
    )

    assert "Widgets" in rendered.plain
    assert "proj" not in rendered.plain
    assert rendered.plain.count(" · ") >= 1
    assert rendered.plain.startswith(f"{rider.name} · rider · Widgets")
