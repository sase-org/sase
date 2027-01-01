"""``sase agent load`` view model and CLI: screenshot, invalid, stale, over-limit."""

from __future__ import annotations

import argparse
import io
import json
from contextlib import redirect_stdout
from types import SimpleNamespace

from rich.console import Console

from sase.ace.tui.widgets._usage_indicator_palette import usage_rejected_style
from sase.agents.cli_load import (
    handle_agents_load,
    _attention_text,
    _charged_table,
    _diagnostics_panel,
    _gauge_text,
    _queued_text,
    _render_load_view,
    _report_to_json_dict,
    _waiting_text,
    _zero_weight_text,
)
from sase.core.runner_slots import capacity_view
from sase.core.local_machine import local_machine_label
from tests._runner_slots_helpers import _live_unless_stopped, _record
from tests.test_capacity_view_models import _model_record
from tests.test_machine_capacity_report import _report_from_records


def _screenshot_view(**kwargs):
    return capacity_view(_report_from_records(_screenshot_records()), **kwargs)


def _screenshot_records():
    from tests.test_machine_capacity_report import _screenshot_records as records

    return records()


def test_screenshot_shape_view_matches_plan_lines() -> None:
    view = _screenshot_view(running_nodes=6)

    assert view.headline == "5 of 8 units in use · 3 headroom"
    assert view.limit_line == (
        "limit 8: ACE override since 1970-01-01, no expiry · config default 10"
    )
    assert view.running_line == "6 running nodes · 5 holding capacity · 1 holding 0"
    assert view.over_limit_note is None
    assert view.total_charged == 5.0
    assert view.admission_blocked is False
    assert view.accounting_unavailable is False

    kinds = {row.name: row.kind for row in view.charged}
    assert kinds["worker-a"] == "default"
    assert kinds["verify-a"] == "verify monitor"
    assert [row.name for row in view.zero_weight] == ["cutover"]
    assert view.waiting_groups == ()
    assert view.queued == ()
    assert view.verdict is not None
    assert view.verdict.tone == "ok"


def test_running_line_omitted_without_running_nodes() -> None:
    assert _screenshot_view().running_line is None


def test_riders_render_as_shared_with_holder() -> None:
    parent = _record("/sess", run_started=True, agent_session="s1")
    child = _record("/sess2", run_started=True, agent_session="s1")
    view = capacity_view(_report_from_records([parent, child]))

    assert [(row.name, row.holder_name) for row in view.riders] == [("sess2", "sess")]
    assert [row.name for row in view.charged] == ["sess"]
    rendered = _render(view)
    assert "shares sess's claim" in rendered
    assert "Running at zero weight" in rendered


def test_waiting_groups_preview_ten_names_in_cli() -> None:
    records = [
        _record(f"/idle-{index:02d}", requested_at=None, run_started=False)
        for index in range(12)
    ]
    view = capacity_view(_report_from_records(records))

    assert [group.reason_code for group in view.waiting_groups] == ["not_started"]
    (group,) = view.waiting_groups
    assert group.count == 12
    assert len(group.members) == 12
    rendered = _render(view)
    compact = " ".join(rendered.split())
    assert "waiting to start (12):" in compact
    assert "idle-00" in compact
    assert "+2 more" in compact
    assert "idle-11" not in compact.split("+2 more")[0]


def test_queued_rows_carry_real_blockers() -> None:
    waiter = _record(
        "/waiter",
        requested_at="2026-07-12T12:01:00Z",
        wait_runners=2,
        wait_priority=10,
        queue_weight=1.0,
        queue_weight_explicit=True,
    )
    records = _screenshot_records() + [waiter]
    view = capacity_view(_report_from_records(records, configured=8, override=None))

    assert len(view.queued) == 1
    (row,) = view.queued
    assert "blocked by capacity" in row.blocker
    assert "budget 2" in row.blocker
    assert row.artifact_dir.endswith("waiter")
    rendered = _render(view)
    assert "Queued for capacity (1)" in rendered
    assert "waiter" in rendered
    assert "blocked by capacity" in rendered


def test_invalid_weight_is_blocked_never_free() -> None:
    bad = _record("/bad", run_started=True)
    assert bad.agent_meta is not None
    object.__setattr__(bad.agent_meta, "queue_weight_invalid", True)
    view = capacity_view(_report_from_records([*_screenshot_records(), bad]))

    assert view.admission_blocked is True
    assert view.total_charged == 5.0
    rendered = _render(view)
    assert "Admission blocked" in rendered
    assert "not free capacity" in rendered
    assert "Needs attention" in rendered
    assert "? free" in rendered


def test_stale_report_says_so() -> None:
    view = capacity_view(
        _report_from_records(_screenshot_records(), scan_current=False)
    )
    assert view.scan_current is False
    rendered = _render(view)
    assert "records changed since scan" in rendered


def test_over_limit_note_names_budgets() -> None:
    waiter = _record(
        "/waiter",
        requested_at="2026-07-12T12:01:00Z",
        wait_runners=2,
        wait_priority=10,
        queue_weight=1.0,
        queue_weight_explicit=True,
    )
    view = capacity_view(
        _report_from_records(
            [*_screenshot_records(), waiter], configured=1, override=None
        )
    )

    assert view.verdict is not None
    assert view.verdict.tone == "over"
    assert "c2" in (view.verdict.detail or "")
    rendered = _render(view)
    assert "Over budget by 4" in rendered
    assert "c2" in rendered
    assert "over" in rendered.lower()


def test_older_core_reports_accounting_unavailable() -> None:
    report = _report_from_records(_screenshot_records())
    object.__setattr__(report, "accounting_available", False)
    object.__setattr__(report, "accounting", ())
    view = capacity_view(report)

    assert view.accounting_unavailable is True
    rendered = _render(view)
    assert "totals only" in rendered
    assert "Using capacity" not in rendered


def test_inactive_records_are_counted_not_listed() -> None:
    records = [
        *_screenshot_records(),
        _record("/dead", run_started=True, stopped_at="2026-07-12T13:00:00Z"),
        _record("/done", run_started=True, done=True, pid=0),
        _record("/hidden", run_started=True, appears_as_agent=False),
    ]
    view = capacity_view(_report_from_records(records, is_live=_live_unless_stopped))
    rendered = _render(view)

    assert "Ignored 3 inactive records:" in rendered
    assert "1 not live" in rendered
    assert "1 not agent records" in rendered
    assert "1 done" in rendered
    assert "dead" not in rendered.split("Ignored")[0]
    assert "(sase agent load -j lists them)" in rendered


def test_json_shape_carries_report_provenance_and_metadata() -> None:
    payload = _report_to_json_dict(_report_from_records(_screenshot_records()))

    assert payload["machine"] == local_machine_label()
    assert payload["occupied_capacity"] == 5.0
    assert payload["effective_limit"] == 8.0
    assert payload["limit"]["configured_limit"] == 10
    assert payload["limit"]["temporary_override"]["limit"] == 8
    assert payload["limit"]["temporary_override"]["source"] == "ace"
    assert len(payload["accounting"]) == 6
    assert len(payload["claims"]) == 6
    assert payload["scan_current"] is True
    assert payload["accounting_valid"] is True
    assert payload["accounting_available"] is True
    assert len(payload["record_inputs"]) == 6


def test_cli_json_flag_emits_exact_report() -> None:
    report = _report_from_records(_screenshot_records())
    args = argparse.Namespace(json=True, rescan=False)
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        handle_agents_load(args, report_fn=lambda force_rescan=False: report)
    payload = json.loads(buffer.getvalue())

    assert payload["occupied_capacity"] == 5.0
    assert payload["machine"] == local_machine_label()
    assert len(payload["accounting"]) == 6


def test_cli_rescan_flag_reaches_report() -> None:
    seen: dict[str, bool] = {}
    report = _report_from_records(_screenshot_records())

    def report_fn(*, force_rescan: bool = False):
        seen["force_rescan"] = force_rescan
        return report

    with redirect_stdout(io.StringIO()):
        handle_agents_load(
            argparse.Namespace(json=True, rescan=True), report_fn=report_fn
        )
    assert seen["force_rescan"] is True


def test_cli_pretty_output_has_all_sections() -> None:
    report = _report_from_records(_screenshot_records())
    view = capacity_view(report, running_nodes=6)
    rendered = _render(view)

    assert "athena · 5 / 8 units in use · 3 free" in rendered
    assert "Using capacity (5 units · 5 agents)" in rendered
    assert "verify monitor" in rendered
    assert "Running at zero weight" in rendered
    assert "wait monitor" in rendered
    assert "Queued for capacity (0)" in rendered
    assert "sase agent load -j" in rendered
    assert view.verdict is not None
    assert view.verdict.title in rendered
    assert "█" in rendered or "░" in rendered


def _render(view) -> str:
    buffer = io.StringIO()
    _render_load_view(view, machine="athena", console=Console(file=buffer, width=120))
    return buffer.getvalue()


def _invalid_only_report():
    bad = _record("/bad", run_started=True, name="invalid-weight")
    assert bad.agent_meta is not None
    object.__setattr__(bad.agent_meta, "queue_weight_invalid", True)
    return _report_from_records([bad])


def test_invalid_only_empty_charged_is_unknown_not_free() -> None:
    view = capacity_view(_invalid_only_report())
    rendered = _render(view)

    assert "No known charged claims — free capacity is unknown" in rendered
    assert "all 8 units are free" not in rendered
    assert "Nothing holds capacity" not in rendered
    assert "Needs attention" in rendered
    assert "? free" in rendered


def test_valid_empty_charged_still_shows_all_free() -> None:
    view = capacity_view(
        _report_from_records([_record("/idle", requested_at=None, run_started=False)])
    )
    rendered = _render(view)

    assert "Nothing holds capacity — all 8 units are free" in rendered
    assert "free capacity is unknown" not in rendered


def test_cli_attention_zero_weight_and_waiting_keep_rich_spans() -> None:
    view = capacity_view(_report_from_records(_screenshot_records(), configured=8))
    zero = _zero_weight_text(view)
    assert zero is not None
    assert zero.spans
    assert any("dim" in str(span.style) for span in zero.spans)

    waiting_view = capacity_view(
        _report_from_records(
            [
                _record(f"/idle-{index:02d}", requested_at=None, run_started=False)
                for index in range(3)
            ]
        )
    )
    waiting = _waiting_text(waiting_view)
    assert waiting is not None
    assert waiting.spans
    assert any("bold" in str(span.style) for span in waiting.spans)

    blocked = capacity_view(_invalid_only_report())
    attention = _attention_text(blocked)
    assert attention is not None
    body = attention.renderable
    assert hasattr(body, "spans")
    assert body.spans
    assert any("yellow" in str(span.style) for span in body.spans)
    diagnostics = _diagnostics_panel(blocked)
    diag_body = diagnostics.renderable
    assert hasattr(diag_body, "spans")
    assert any("red" in str(span.style) for span in diag_body.spans)


def test_cli_model_column_mixed_providers_monitor_queued_and_unknown() -> None:
    records = [
        _model_record(
            "/worker-a",
            model="opus",
            provider="claude",
            effort="xhigh",
            name="worker-a",
        ),
        _model_record("/agy-a", model="kimi-k2.5", provider="agy", name="agy-a"),
        _model_record(
            "/verify-a",
            model="sonnet",
            provider="claude",
            agent_session="verify-a",
            agent_session_role="monitor",
            monitor_id="verify-a-turn",
            queue_weight=1.0,
            name="verify-a",
        ),
        _record("/unknown-a", run_started=True, name="unknown-a"),
        _model_record(
            "/waiter",
            model="grok-4.6",
            provider="grok",
            requested_at="2026-07-12T12:01:00Z",
            wait_runners=2,
            wait_priority=10,
            queue_weight=1.0,
            queue_weight_explicit=True,
            name="waiter",
        ),
        _model_record(
            "/zero",
            model="gpt-6-astra",
            provider="codex",
            effort="xhigh",
            queue_weight=0.0,
            queue_weight_explicit=True,
            name="zero",
        ),
        _model_record(
            "/holder",
            model="holder-m",
            provider="codex",
            agent_session="s1",
            name="holder",
        ),
        _model_record(
            "/rider",
            model="rider-m",
            provider="claude",
            agent_session="s1",
            name="rider",
        ),
    ]
    view = capacity_view(_report_from_records(records, configured=8, override=None))
    rendered = _render(view)
    charged = _charged_table(view).renderable
    queued = _queued_text(view)
    assert charged.columns[2].header == "MODEL"
    assert queued.renderable.columns[2].header == "MODEL"
    assert queued.renderable.columns[3].header == "KIND"
    assert "opus@xhigh" in rendered
    assert "kimi-k2.5" in rendered
    assert "grok-4.6" in rendered
    assert "gpt-6-astra@xhigh" in rendered
    assert "rider-m" in rendered
    assert "—" in rendered
    assert "sonnet" not in rendered
    assert "verify monitor" in rendered
    model_cells = [cell.plain for cell in charged.columns[2]._cells]
    assert "opus@xhigh" in model_cells
    assert "kimi-k2.5" in model_cells
    assert "—" in model_cells
    assert "" in model_cells
    opus = next(
        cell
        for cell in charged.columns[2]._cells
        if getattr(cell, "plain", "") == "opus@xhigh"
    )
    assert opus.spans
    queued_models = [cell.plain for cell in queued.renderable.columns[2]._cells]
    assert "grok-4.6" in queued_models
    zero = _zero_weight_text(view)
    assert zero is not None
    assert "gpt-6-astra@xhigh" in zero.plain
    assert "rider-m" in zero.plain


def test_kind_names_the_role_each_turn_runs_under() -> None:
    queued = {"requested_at": "2026-07-12T12:01:00Z", "run_started": False}
    records = [
        _model_record("/planner", model="opus", agent_role="planner"),
        _model_record("/coder", model="opus", agent_role="worker"),
        _model_record("/plain", model="opus"),
        _model_record(
            "/verify",
            agent_role="worker",
            agent_session="verify",
            agent_session_role="monitor",
            monitor_id="verify-turn",
        ),
        _record("/gate", run_started=True, agent_session_role="gate"),
        _model_record("/next", model="opus", agent_role="worker", **queued),
        _model_record("/line", model="opus", **queued),
    ]
    report = _report_from_records(records, configured=32, override=None)
    view = capacity_view(report)

    held = {row.name: row.kind for row in view.charged}
    assert held == {
        "planner": "planner",
        "coder": "worker",
        "plain": "default",
        "verify": "verify monitor",
        "gate": "gate",
    }
    assert {row.name: row.kind for row in view.queued} == {
        "next": "worker",
        "line": "default",
    }
    assert all(row.role is None for row in view.queued)
    cells = _queued_text(view).renderable.columns[3]._cells
    assert sorted(cells) == ["default", "worker"]
    roles = {
        item["artifact_dir"]: item["agent_role"]
        for item in _report_to_json_dict(report)["record_inputs"]
    }
    assert (roles["/planner"], roles["/plain"]) == ("planner", None)


def test_cli_json_flag_carries_additive_record_input_model_keys() -> None:
    record = _model_record(
        "/worker-a",
        model="opus",
        provider="claude",
        effort="xhigh",
        alias="large",
    )
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        handle_agents_load(
            argparse.Namespace(json=True, rescan=False),
            report_fn=lambda force_rescan=False: _report_from_records([record]),
        )
    payload = json.loads(buffer.getvalue())
    entry = next(
        item for item in payload["record_inputs"] if item["artifact_dir"] == "/worker-a"
    )
    assert entry["model"] == "opus"
    assert entry["llm_provider"] == "claude"
    assert entry["reasoning_effort"] == "xhigh"
    assert entry["model_alias"] == "large"
    assert "model_advisory_severity" in entry


def test_cli_attention_line_shows_member_model_token() -> None:
    bad = _model_record("/bad", model="flagged-model", provider="claude", name="bad")
    assert bad.agent_meta is not None
    object.__setattr__(bad.agent_meta, "queue_weight_invalid", True)
    view = capacity_view(_report_from_records([bad]))
    attention = _attention_text(view)
    assert attention is not None
    assert "flagged-model" in attention.renderable.plain


def test_cli_non_llm_roles_are_explicit_without_inherited_models() -> None:
    queued_row = SimpleNamespace(
        queue_position=1,
        name="queued-verify",
        model=SimpleNamespace(model="inherited-opus", provider="claude"),
        role="verify monitor",
        kind="verify monitor",
        requested_weight=1.0,
        waiting_seconds=30.0,
        blocker="blocked by capacity",
        tone="capacity",
    )
    queued = _queued_text(SimpleNamespace(queued=(queued_row,))).renderable
    assert queued.columns[2]._cells[0].plain == ""
    assert queued.columns[3]._cells[0] == "verify monitor"
    assert "inherited-opus" not in " ".join(
        cell.plain for cell in queued.columns[2]._cells
    )

    zero_row = SimpleNamespace(
        name="zero-wait",
        model=SimpleNamespace(model="inherited-opus", provider="claude"),
        role="wait monitor",
        kind="wait monitor",
        running_seconds=60.0,
        weight_source="explicit_zero",
        authored_budget=None,
        rider_names=(),
    )
    rider = SimpleNamespace(
        name="rider-wait",
        model=SimpleNamespace(model="inherited-opus", provider="claude"),
        role="wait monitor",
        running_seconds=30.0,
        holder_name="holder",
    )
    zero_text = _zero_weight_text(
        SimpleNamespace(zero_weight=(zero_row,), riders=(rider,))
    )
    assert zero_text is not None
    zero_lines = zero_text.plain.splitlines()
    assert zero_lines[1].count("wait monitor") == 1
    assert "inherited-opus" not in zero_text.plain
    assert "rider (wait monitor)" in zero_text.plain

    attention = _attention_text(
        SimpleNamespace(
            attention_groups=(
                SimpleNamespace(
                    members=("attention-gate",),
                    member_models=(SimpleNamespace(model="inherited-opus"),),
                    member_roles=("gate",),
                    reason_label="invalid weight",
                ),
            ),
            diagnostics=(),
        )
    )
    assert attention is not None
    attention_text = attention.renderable.plain
    assert attention_text.split().count("gate") == 1
    assert "inherited-opus" not in attention_text


def test_cli_blocked_gauge_styles_known_used_as_rejected() -> None:
    bad = _record("/bad", run_started=True)
    assert bad.agent_meta is not None
    object.__setattr__(bad.agent_meta, "queue_weight_invalid", True)
    view = capacity_view(_report_from_records([*_screenshot_records(), bad]))
    gauge = _gauge_text(view, width=32)
    assert gauge is not None
    rejected = usage_rejected_style(dark=True)
    used = [span for span in gauge.spans if "█" in gauge.plain[span.start : span.end]]
    assert used
    assert any(rejected in str(span.style) for span in used)
