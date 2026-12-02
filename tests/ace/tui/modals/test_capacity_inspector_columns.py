"""Coverage for the capacity inspector's shared column plan and identity cells."""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

from rich.cells import cell_len
from rich.text import Text

from sase.ace.tui.modals._capacity_inspector_columns import (
    build_capacity_column_plan,
    model_role_cell,
)
from sase.ace.tui.modals._capacity_inspector_render import (
    render_capacity_row,
    render_detail,
)
from sase.ace.tui.modals.capacity_inspector_options import build_capacity_options
from sase.core.runner_slots import CapacityModelIdentity, capacity_view
from tests.ace.tui.visual._capacity_inspector_fixtures import busy_report
from tests.ace.tui.visual._capacity_inspector_fixtures import blocked_report


def _view(*, charged=(), queued=(), groups=()):
    return SimpleNamespace(
        accounting_unavailable=False,
        diagnostics=(),
        attention_groups=(),
        charged=charged,
        total_charged=sum(row.charged_weight for row in charged),
        queued=queued,
        zero_weight=(),
        riders=(),
        waiting_groups=groups,
        inactive_groups=(),
    )


def _option(options, option_id: str):
    return next(option for option in options if option.id == option_id)


def _row_text(option) -> str:
    prompt = option.prompt
    return prompt.plain if isinstance(prompt, Text) else str(prompt)


def test_column_plan_fits_fractional_marks_and_shrinks_name_before_model() -> None:
    identity = CapacityModelIdentity(
        model="a-very-long-model-name-that-needs-truncation",
        provider="claude",
        effort="xhigh",
    )
    holder = SimpleNamespace(
        name="a-very-long-agent-name-that-needs-truncation",
        charged_weight=0.25,
        model=identity,
        role=None,
        running_seconds=11 * 60,
    )
    folded = SimpleNamespace(
        count=1,
        reason_label="waiting to start",
        members=("folded-member",),
        member_models=(
            CapacityModelIdentity(model="another-long-model", provider="grok"),
        ),
        member_roles=(None,),
    )
    plan = build_capacity_column_plan(
        _view(charged=(holder,), groups=(folded,)),
        96,
    )

    assert plan.mark_width == cell_len("▰0.25")
    assert plan.name_width == 27
    assert plan.model_width == 34
    assert plan.note_width >= 16
    assert plan.show_effort

    row = render_capacity_row(
        plan=plan,
        mark="▰0.25",
        name=holder.name,
        model_role=model_role_cell(identity, None, plan=plan, dark=True),
        note="explicit weight",
        age="11m",
    )
    assert row.plain.startswith("▰0.25")
    assert row.plain.endswith("11m")
    assert cell_len(row.plain) == 96


def test_narrow_column_plan_omits_effort_for_every_model_cell() -> None:
    identity = CapacityModelIdentity(
        model="gpt-6-astra", provider="codex", effort="xhigh"
    )
    holder = SimpleNamespace(
        name="holder",
        charged_weight=1.0,
        model=identity,
        role=None,
        running_seconds=60,
    )
    plan = build_capacity_column_plan(_view(charged=(holder,)), 80)

    token = model_role_cell(identity, None, plan=plan, dark=True)
    role = model_role_cell(None, "verify monitor", plan=plan, dark=True)

    assert not plan.show_effort
    assert token.plain == "gpt-6-astra"
    assert role.plain == "verify monitor"
    assert all("@" not in cell.plain for cell in (token, role))


def test_model_role_cells_cover_unknown_planned_light_and_role_states() -> None:
    identity = CapacityModelIdentity(
        model="opus",
        provider="claude",
        effort="xhigh",
        advisory_severity="warning",
        planned=True,
    )
    model_row = SimpleNamespace(
        name="row",
        charged_weight=1.0,
        model=identity,
        role=None,
        running_seconds=60,
    )
    wide = build_capacity_column_plan(_view(charged=(model_row,)), 110)
    narrow = build_capacity_column_plan(_view(), 80)

    planned = model_role_cell(identity, None, plan=wide, dark=True, queued=True)
    light = model_role_cell(identity, None, plan=wide, dark=False)
    unknown = model_role_cell(None, None, plan=wide, dark=True)
    gate = model_role_cell(None, "gate", plan=narrow, dark=False)

    assert planned.plain == "opus@xhigh ⚠"
    assert all("dim" in str(span.style) for span in planned.spans)
    assert light.plain == "opus@xhigh ⚠"
    assert light.style is not None
    effort_offset = light.plain.index("@")
    assert any(
        span.start <= effort_offset < span.end and "dim" in str(span.style)
        for span in light.spans
    )
    assert unknown.plain == "—" and unknown.style == "dim"
    assert gate.plain == "gate"
    assert all("cyan" in str(span.style) for span in gate.spans)


def test_options_project_recorded_models_roles_and_folded_member_models() -> None:
    view = capacity_view(busy_report(), running_nodes=9)
    options, _, _, _ = build_capacity_options(
        view,
        expanded_groups={"not_started"},
        width=110,
        dark=True,
    )
    holder = _row_text(_option(options, "agent:/holder-heavy"))
    monitor = _row_text(_option(options, "agent:/verify-monitor"))
    queued = _row_text(_option(options, "agent:/queue-1"))
    rider = _row_text(_option(options, "agent:/verify-rider"))
    member = _row_text(_option(options, "member:not_started:/waiting-1"))
    queued_prompt = _option(options, "agent:/queue-1").prompt

    assert "gpt-6-astra@xhigh" in holder
    assert "verify monitor" in monitor and "opus" not in monitor
    assert "gpt-6.1-sol@xhigh" in queued
    queued_offset = queued.index("gpt-6.1-sol")
    assert any(
        span.start <= queued_offset < span.end and "dim" in str(span.style)
        for span in queued_prompt.spans
    )
    assert "muse-spark-1.3-contributor@xhigh ⚠" in rider
    assert "grok-4.6@high" in member


def test_narrow_options_keep_models_but_drop_effort_for_all_rows() -> None:
    view = capacity_view(busy_report(), running_nodes=9)
    options, _, _, _ = build_capacity_options(
        view,
        expanded_groups={"not_started"},
        width=80,
        dark=True,
    )
    rows = [
        option for option in options if option.id and option.id.startswith("agent:")
    ]
    rows.extend(
        option for option in options if option.id and option.id.startswith("member:")
    )
    text = "\n".join(_row_text(option) for option in rows)

    assert "gpt-6-astra" in text
    assert "gpt-6.1-sol" in text
    assert "verify monitor" in text
    assert "@xhigh" not in text
    assert "@high" not in text
    assert "…" in _row_text(_option(options, "agent:/queue-1"))


def test_attention_rows_render_member_models() -> None:
    report = blocked_report()
    object.__setattr__(
        report,
        "record_inputs",
        tuple(
            replace(
                record_input,
                model="opus",
                llm_provider="claude",
                reasoning_effort="high",
            )
            if record_input.artifact_dir == "/invalid-weight"
            else record_input
            for record_input in report.record_inputs
        ),
    )
    options, _, _, _ = build_capacity_options(
        capacity_view(report),
        expanded_groups=set(),
        width=110,
        dark=True,
    )

    assert "opus@high" in _row_text(_option(options, "agent:/invalid-weight"))


def test_parallel_member_keeps_its_model_and_adds_parallel_note() -> None:
    row = SimpleNamespace(
        name="parallel-member",
        artifact_dir="/parallel-member",
        kind="parallel member",
        charged_weight=1.0,
        weight_source="default",
        authored_budget=None,
        rider_names=(),
        running_seconds=60,
        model=CapacityModelIdentity(model="opus", provider="claude"),
        role=None,
    )
    options, _, _, _ = build_capacity_options(
        _view(charged=(row,)),
        expanded_groups=set(),
        width=110,
        dark=True,
    )

    rendered = _row_text(_option(options, "agent:/parallel-member"))
    assert "opus" in rendered
    assert "parallel" in rendered


def test_detail_strip_uses_recorded_identity_and_lists_rider_models() -> None:
    view = capacity_view(busy_report(), running_nodes=9)
    holder = next(row for row in view.charged if row.artifact_dir == "/holder-heavy")
    monitor = next(row for row in view.charged if row.artifact_dir == "/verify-monitor")
    queued = view.queued[0]
    member_group = next(
        group
        for group in view.waiting_groups
        if "/waiting-1" in group.member_artifact_dirs
    )
    member_index = member_group.member_artifact_dirs.index("/waiting-1")
    member = SimpleNamespace(
        name=member_group.members[member_index],
        model=member_group.member_models[member_index],
        role=member_group.member_roles[member_index],
    )

    holder_detail = render_detail(
        view=view, target_kind="holder", row=holder, group=None
    ).plain
    monitor_detail = render_detail(
        view=view, target_kind="holder", row=monitor, group=None
    ).plain
    queued_detail = render_detail(
        view=view, target_kind="queued", row=queued, group=None
    ).plain
    member_detail = render_detail(
        view=view, target_kind="member", row=member, group=member_group
    ).plain

    assert "CODEX(gpt-6-astra) @ xhigh ← @large" in holder_detail
    assert "no model — this turn runs a command" in monitor_detail
    assert "rider models:" in monitor_detail
    assert "muse-spark-1.3-contributor" in monitor_detail
    assert "planned CODEX(gpt-6.1-sol)" in queued_detail
    assert "selection may change before admission" in queued_detail
    assert "GROK(grok-4.6) @ high" in member_detail


def test_gate_detail_suppresses_inherited_model_label() -> None:
    identity = CapacityModelIdentity(model="opus", provider="claude")
    gate = SimpleNamespace(
        name="gate-run",
        kind="gate",
        role="gate",
        model=identity,
        project_key="",
        charged_weight=1.0,
        weight_source="default",
        since=None,
        running_seconds=60,
        rider_names=(),
        artifact_dir="/gate-run",
        authored_budget=None,
    )
    view = SimpleNamespace(riders=())
    detail = render_detail(
        view=view,
        target_kind="holder",
        row=gate,
        group=None,
    ).plain

    assert identity.model not in detail
    assert "gate" in detail
    assert "no model — this turn runs a command" in detail


def test_unknown_model_detail_is_explicit() -> None:
    holder = SimpleNamespace(
        name="unknown-run",
        kind="worker",
        role=None,
        model=None,
        project_key="",
        charged_weight=1.0,
        weight_source="default",
        since=None,
        running_seconds=60,
        rider_names=(),
        artifact_dir="/unknown-run",
        authored_budget=None,
    )
    detail = render_detail(
        view=SimpleNamespace(riders=()),
        target_kind="holder",
        row=holder,
        group=None,
    ).plain

    assert "model unknown" in detail
