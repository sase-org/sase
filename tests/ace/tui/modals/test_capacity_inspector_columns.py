"""Coverage for the capacity inspector's shared column plan and identity cells."""

from __future__ import annotations

import asyncio
import builtins
from dataclasses import replace
import os
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest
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
from sase.llm_provider import config as llm_config
from sase.project_display_names import ProjectDisplaySnapshot
from tests.ace.tui.visual._capacity_inspector_fixtures import busy_report
from tests.ace.tui.visual._capacity_inspector_fixtures import blocked_report
from tests.test_capacity_view_models import _model_record
from tests.test_machine_capacity_report import _report_from_records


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
        queue_lanes=(),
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


def test_detail_headings_include_each_non_llm_role_once() -> None:
    inherited = CapacityModelIdentity(model="opus", provider="claude")
    cases = (
        (
            "holder",
            SimpleNamespace(
                name="verify-holder",
                kind="verify monitor",
                role="verify monitor",
                model=inherited,
                project_key="",
                charged_weight=1.0,
                weight_source="default",
                since=None,
                running_seconds=60,
                rider_names=(),
                artifact_dir="/verify-holder",
                authored_budget=None,
            ),
            None,
            ("verify monitor",),
        ),
        (
            "zero",
            SimpleNamespace(
                name="wait-holder",
                kind="wait monitor",
                role="wait monitor",
                model=inherited,
                project_key="",
                charged_weight=0.0,
                weight_source="explicit_zero",
                since=None,
                running_seconds=60,
                rider_names=(),
                artifact_dir="/wait-holder",
                authored_budget=None,
            ),
            None,
            ("wait monitor",),
        ),
        (
            "rider",
            SimpleNamespace(
                name="wait-rider",
                role="wait monitor",
                model=inherited,
                project_key="",
                holder_name="holder",
            ),
            None,
            ("wait monitor",),
        ),
        (
            "queued",
            SimpleNamespace(
                name="queued-verify",
                role="verify monitor",
                model=inherited,
                project_key="",
                queue_position=1,
                requested_weight=1.0,
                waiting_seconds=30,
                blocker="blocked by capacity",
                blockers=(),
            ),
            None,
            ("verify monitor",),
        ),
        (
            "member",
            SimpleNamespace(
                name="gate-member",
                role="gate",
                model=inherited,
            ),
            SimpleNamespace(reason_label="Not started"),
            ("gate",),
        ),
    )

    for target_kind, row, group, roles in cases:
        detail = render_detail(
            view=SimpleNamespace(riders=()),
            target_kind=target_kind,
            row=row,
            group=group,
        ).plain
        for role in roles:
            assert detail.splitlines()[0].split(" · ").count(role) == 1
        assert "opus" not in detail


def test_unknown_queued_detail_says_selection_may_change() -> None:
    row = SimpleNamespace(
        name="queued-unknown",
        role=None,
        kind="planner",
        model=None,
        project_key="",
        queue_position=1,
        requested_weight=1.0,
        waiting_seconds=30,
        blocker="blocked by capacity",
        blockers=(),
    )
    detail = render_detail(
        view=SimpleNamespace(riders=()),
        target_kind="queued",
        row=row,
        group=None,
    ).plain

    assert detail.startswith("queued-unknown · planner · model unknown")
    assert "selection may change before admission" in detail


def test_degraded_registry_report_renders_without_more_discovery_or_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.llm_provider import _registry_state as registry_state
    from sase.llm_provider import registry

    discovery_calls: list[int] = []

    def _registry_unavailable() -> dict[str, object]:
        discovery_calls.append(threading.get_ident())
        raise RuntimeError("registry unavailable")

    monkeypatch.setattr(
        registry_state, "_direct_metadata_payload", _registry_unavailable
    )
    monkeypatch.setattr(registry_state, "_published_llm_metadata_payload", None)
    registry_state.cached_metadata_payload.cache_clear()
    try:
        report = _report_from_records(
            [
                _model_record(
                    "/degraded-agy",
                    model="gemini-3.8-flash-high",
                    provider="agy",
                    effort="xhigh",
                )
            ]
        )
        calls_after_report = len(discovery_calls)
        assert calls_after_report > 0
        view = capacity_view(report)
        row = next(
            item for item in view.charged if item.artifact_dir == "/degraded-agy"
        )

        config_calls: list[str] = []
        file_reads: list[str] = []
        color_discovery_calls: list[str] = []

        def _forbidden_config(*args: object, **kwargs: object) -> str:
            config_calls.append("resolve_model_alias")
            raise AssertionError("render path resolved model config")

        def _forbidden_read(*args: object, **kwargs: object) -> object:
            file_reads.append("read")
            raise AssertionError("render path read the filesystem")

        def _forbidden_color_discovery() -> dict[str, str]:
            color_discovery_calls.append("provider colors")
            raise AssertionError("render path discovered plugin colors")

        monkeypatch.setattr(llm_config, "resolve_model_alias", _forbidden_config)
        monkeypatch.setattr(
            registry, "provider_cli_status_color_map", _forbidden_color_discovery
        )
        monkeypatch.setattr(builtins, "open", _forbidden_read)
        monkeypatch.setattr(Path, "open", _forbidden_read)
        monkeypatch.setattr(os, "scandir", _forbidden_read)

        options, _, _, _ = build_capacity_options(
            view,
            expanded_groups=set(),
            width=110,
            dark=True,
        )
        option = _option(options, "agent:/degraded-agy")
        detail = render_detail(
            view=view,
            target_kind="holder",
            row=row,
            group=None,
            snapshot=ProjectDisplaySnapshot({"proj": "Project"}),
        )

        assert "gemini-3.8-flash-high" in _row_text(option)
        assert "AGY(gemini-3.8-flash-high)" in detail.plain
        assert len(discovery_calls) == calls_after_report
        assert config_calls == []
        assert file_reads == []
        assert color_discovery_calls == []
    finally:
        registry_state.cached_metadata_payload.cache_clear()


def test_off_thread_registry_warmup_publishes_plugin_hues_for_memory_only_render(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.llm_provider import _registry_state as registry_state
    from sase.llm_provider import registry

    metadata_threads: list[int] = []
    main_thread = threading.get_ident()

    def _metadata_payload() -> dict[str, object]:
        metadata_threads.append(threading.get_ident())
        return {
            "providers": {"third-party": {"supported_reasoning_efforts": []}},
            "model_advisories": {},
            "provider_cli_status_colors": {"third-party": "#3366FF"},
        }

    monkeypatch.setattr(registry_state, "_direct_metadata_payload", _metadata_payload)
    monkeypatch.setattr(registry_state, "_published_llm_metadata_payload", None)
    registry_state.cached_metadata_payload.cache_clear()
    try:
        report = asyncio.run(
            asyncio.to_thread(
                _report_from_records,
                [
                    _model_record(
                        "/plugin-model",
                        model="custom-model",
                        provider="third-party",
                        effort="xhigh",
                    )
                ],
            )
        )
        assert metadata_threads
        assert all(thread_id != main_thread for thread_id in metadata_threads)
        assert registry.provider_cli_status_color_map_memory() == {
            "third-party": "#3366FF"
        }
        view = capacity_view(report)
        row = next(
            item for item in view.charged if item.artifact_dir == "/plugin-model"
        )

        def _forbidden(*args: object, **kwargs: object) -> object:
            raise AssertionError("render path requested registry or config resolution")

        monkeypatch.setattr(registry_state, "_direct_metadata_payload", _forbidden)
        monkeypatch.setattr(registry, "provider_cli_status_color_map", _forbidden)
        monkeypatch.setattr(llm_config, "resolve_model_alias", _forbidden)

        options, _, _, _ = build_capacity_options(
            view,
            expanded_groups=set(),
            width=110,
            dark=True,
        )
        option = _option(options, "agent:/plugin-model")
        detail = render_detail(
            view=view,
            target_kind="holder",
            row=row,
            group=None,
            snapshot=ProjectDisplaySnapshot({"proj": "Project"}),
        )

        assert any("#84A3FF" in str(span.style) for span in option.prompt.spans)
        assert "THIRD-PARTY(custom-model)" in detail.plain
        assert any("#3366FF" in str(span.style) for span in detail.spans)
    finally:
        registry_state.cached_metadata_payload.cache_clear()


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
