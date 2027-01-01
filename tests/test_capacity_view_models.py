"""Model identity in the capacity report and shared view (sase-1wd.2)."""

from __future__ import annotations

from typing import Any

import pytest

from sase.ace.tui.actions.event_refresh._auto_refresh_capacity_signatures import (
    freeze_capacity_value,
)
from sase.core.agent_scan_wire import AgentSessionTurnWire, RunningMarkerWire
from sase.core.runner_slots import (
    CapacityModelIdentity,
    capacity_view,
    machine_capacity_report_to_json_dict,
)
from sase.integrations.provider_palette import provider_style_for
from sase.llm_provider.model_label import (
    compact_model_token,
    middle_truncate,
    model_value_text,
    recorded_model_value_text,
)
from tests._runner_slots_helpers import _record
from tests.test_machine_capacity_report import _report_from_records


def _model_record(path: str, **kwargs: Any) -> Any:
    """Build a run-started record carrying recorded model facts."""
    model = kwargs.pop("model", None)
    provider = kwargs.pop("provider", None)
    effort = kwargs.pop("effort", None)
    alias = kwargs.pop("alias", None)
    running = kwargs.pop("running", None)
    agent_role = kwargs.pop("agent_role", None)
    kwargs.setdefault("run_started", True)
    record = _record(path, **kwargs)
    meta = record.agent_meta
    assert meta is not None
    if model is not None:
        object.__setattr__(meta, "model", model)
    if provider is not None:
        object.__setattr__(meta, "llm_provider", provider)
    if effort is not None:
        object.__setattr__(meta, "reasoning_effort", effort)
    if alias is not None:
        object.__setattr__(meta, "model_alias", alias)
    if agent_role is not None:
        object.__setattr__(meta, "agent_role", agent_role)
    if running is not None:
        object.__setattr__(record, "running", running)
    return record


def _inputs_by_dir(report: Any) -> dict[str, Any]:
    return {item.artifact_dir: item for item in report.record_inputs}


def test_monitor_turn_suppresses_model_identity() -> None:
    record = _model_record(
        "/verify-a",
        model="opus",
        provider="claude",
        effort="xhigh",
        alias="large",
        agent_session="verify-a",
        agent_session_role="monitor",
        monitor_id="verify-a-turn",
        queue_weight=1.0,
    )
    report = _report_from_records([record])
    inputs = _inputs_by_dir(report)["/verify-a"]
    assert inputs.model is None
    assert inputs.llm_provider is None
    assert inputs.reasoning_effort is None
    assert inputs.model_alias is None
    assert inputs.model_advisory_severity is None

    view = capacity_view(report)
    holder = next(row for row in view.charged if row.artifact_dir == "/verify-a")
    assert holder.model is None
    assert holder.role == "verify monitor"
    assert holder.kind == "verify monitor"


def test_explicit_zero_monitor_is_wait_monitor() -> None:
    record = _model_record(
        "/cutover",
        model="opus",
        provider="claude",
        agent_session="cutover",
        agent_session_role="monitor",
        monitor_id="cutover-turn",
        queue_weight=0.0,
        queue_weight_explicit=True,
    )
    view = capacity_view(_report_from_records([record]))
    assert [row.kind for row in view.zero_weight] == ["wait monitor"]
    assert view.zero_weight[0].model is None
    assert view.zero_weight[0].role == "wait monitor"


def test_gate_role_suppresses_model_identity() -> None:
    record = _model_record("/gate", model="opus", provider="claude")
    assert record.agent_meta is not None
    object.__setattr__(record.agent_meta, "agent_session_role", "gate")
    object.__setattr__(
        record.agent_meta,
        "agent_session_turn",
        AgentSessionTurnWire(kind="gate", id="g1", state="pending"),
    )
    report = _report_from_records([record])
    inputs = _inputs_by_dir(report)["/gate"]
    assert inputs.model is None
    assert inputs.llm_provider is None
    view = capacity_view(report)
    groups = [g for g in view.waiting_groups if g.reason_code == "pending_gate"]
    assert groups
    index = groups[0].member_artifact_dirs.index("/gate")
    assert groups[0].member_models[index] is None
    assert groups[0].member_roles[index] == "gate"


def test_empty_and_at_prefixed_models_are_unknown() -> None:
    records = [
        _model_record("/empty", model="", provider="claude"),
        _model_record("/alias-only", model="@large", provider="claude"),
    ]
    report = _report_from_records(records)
    inputs = _inputs_by_dir(report)
    assert inputs["/empty"].model is None
    assert inputs["/alias-only"].model is None
    assert inputs["/alias-only"].llm_provider is None

    view = capacity_view(report)
    by_dir = {row.artifact_dir: row for row in view.charged}
    assert by_dir["/empty"].model is None
    assert by_dir["/empty"].role is None
    assert by_dir["/alias-only"].model is None
    assert by_dir["/alias-only"].role is None


def test_running_marker_fallback_keeps_meta_effort_and_alias() -> None:
    record = _model_record(
        "/fallback",
        effort="xhigh",
        alias="large",
        provider="claude",
        running=RunningMarkerWire(model="opus", llm_provider="codex"),
    )
    report = _report_from_records([record])
    inputs = _inputs_by_dir(report)["/fallback"]
    assert inputs.model == "opus"
    # The marker supplies its model/provider pair; effort and alias stay on meta.
    assert inputs.llm_provider == "codex"
    assert inputs.reasoning_effort == "xhigh"
    assert inputs.model_alias == "large"
    payload = machine_capacity_report_to_json_dict(report)
    entry = next(
        item for item in payload["record_inputs"] if item["artifact_dir"] == "/fallback"
    )
    assert entry["model"] == "opus"
    assert entry["llm_provider"] == "codex"
    row = next(
        row for row in capacity_view(report).charged if row.artifact_dir == "/fallback"
    )
    assert row.model is not None
    assert row.model.model == "opus"
    assert row.model.provider == "codex"
    assert row.model.effort == "xhigh"


def test_running_marker_fallback_gates_effort_by_marker_provider() -> None:
    record = _model_record(
        "/fallback-agy",
        effort="xhigh",
        alias="large",
        provider="claude",
        running=RunningMarkerWire(
            model="gemini-3.8-flash-high",
            llm_provider="agy",
        ),
    )
    report = _report_from_records([record])
    inputs = _inputs_by_dir(report)["/fallback-agy"]
    assert inputs.model == "gemini-3.8-flash-high"
    assert inputs.llm_provider == "agy"
    assert inputs.reasoning_effort is None
    assert inputs.model_alias == "large"

    payload = machine_capacity_report_to_json_dict(report)
    entry = next(
        item
        for item in payload["record_inputs"]
        if item["artifact_dir"] == "/fallback-agy"
    )
    assert entry["llm_provider"] == "agy"
    assert entry["reasoning_effort"] is None
    row = next(
        row
        for row in capacity_view(report).charged
        if row.artifact_dir == "/fallback-agy"
    )
    assert row.model is not None
    assert row.model.provider == "agy"
    assert row.model.effort is None


def test_running_marker_without_provider_does_not_borrow_meta_provider() -> None:
    record = _model_record(
        "/fallback-unknown-provider",
        effort="xhigh",
        provider="claude",
        running=RunningMarkerWire(model="opus", llm_provider=None),
    )
    report = _report_from_records([record])
    inputs = _inputs_by_dir(report)["/fallback-unknown-provider"]
    assert inputs.model == "opus"
    assert inputs.llm_provider is None
    assert inputs.reasoning_effort == "xhigh"

    payload = machine_capacity_report_to_json_dict(report)
    entry = next(
        item
        for item in payload["record_inputs"]
        if item["artifact_dir"] == "/fallback-unknown-provider"
    )
    assert entry["llm_provider"] is None
    assert entry["reasoning_effort"] == "xhigh"
    row = next(
        row
        for row in capacity_view(report).charged
        if row.artifact_dir == "/fallback-unknown-provider"
    )
    assert row.model is not None
    assert row.model.provider is None
    assert row.model.effort == "xhigh"


def test_running_marker_provider_fallback() -> None:
    record = _model_record(
        "/fallback-provider",
        running=RunningMarkerWire(model="opus", llm_provider="codex"),
    )
    inputs = _inputs_by_dir(_report_from_records([record]))["/fallback-provider"]
    assert inputs.model == "opus"
    assert inputs.llm_provider == "codex"


def test_agy_effort_gated_claude_effort_kept() -> None:
    records = [
        _model_record(
            "/agy", model="gemini-3.8-flash-high", provider="agy", effort="xhigh"
        ),
        _model_record("/claude", model="opus", provider="claude", effort="xhigh"),
    ]
    inputs = _inputs_by_dir(_report_from_records(records))
    assert inputs["/agy"].reasoning_effort is None
    assert inputs["/agy"].model == "gemini-3.8-flash-high"
    assert inputs["/claude"].reasoning_effort == "xhigh"


def test_advisory_severity_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.llm_provider.registry.model_advisory_for",
        lambda model: {"severity": "warning"},
    )
    record = _model_record("/flagged", model="opus", provider="claude")
    inputs = _inputs_by_dir(_report_from_records([record]))["/flagged"]
    assert inputs.model_advisory_severity == "warning"


def test_registry_failure_degrades_report(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("registry down")

    monkeypatch.setattr(
        "sase.llm_provider.registry.reasoning_effort_is_honoured", _boom
    )
    monkeypatch.setattr("sase.llm_provider.registry.model_advisory_for", _boom)
    record = _model_record("/degraded", model="opus", provider="claude", effort="xhigh")
    report = _report_from_records([record])
    inputs = _inputs_by_dir(report)["/degraded"]
    # Unknown capability shows the effort; no advisory is recorded.
    assert inputs.model == "opus"
    assert inputs.reasoning_effort == "xhigh"
    assert inputs.model_advisory_severity is None
    assert capacity_view(report).charged


def test_json_keys_are_additive() -> None:
    record = _model_record(
        "/worker", model="opus", provider="claude", effort="xhigh", alias="large"
    )
    report = _report_from_records([record])
    payload = machine_capacity_report_to_json_dict(report)
    (entry,) = [
        item for item in payload["record_inputs"] if item["artifact_dir"] == "/worker"
    ]
    assert entry["model"] == "opus"
    assert entry["llm_provider"] == "claude"
    assert entry["reasoning_effort"] == "xhigh"
    assert entry["model_alias"] == "large"
    assert entry["model_advisory_severity"] is None
    # Pre-existing keys are untouched.
    assert entry["turn_kind"] is None
    assert entry["run_started_at"] is not None


def test_visible_signature_changes_when_only_model_changes() -> None:
    first = _report_from_records([_model_record("/w", model="opus", provider="claude")])
    second = _report_from_records(
        [_model_record("/w", model="sonnet", provider="claude")]
    )
    assert freeze_capacity_value(first.record_inputs) != freeze_capacity_value(
        second.record_inputs
    )
    same = _report_from_records([_model_record("/w", model="opus", provider="claude")])
    assert freeze_capacity_value(first.record_inputs) == freeze_capacity_value(
        same.record_inputs
    )


def test_projection_onto_holder_rider_queued_and_member_rows() -> None:
    records = [
        _model_record("/holder", model="opus", provider="claude", effort="xhigh"),
        _model_record(
            "/sess", model="sess-model", provider="codex", agent_session="s1"
        ),
        _model_record(
            "/sess2", model="rider-model", provider="codex", agent_session="s1"
        ),
        _model_record(
            "/waiter",
            model="queued-model",
            provider="claude",
            requested_at="2026-07-12T13:00:00Z",
            wait_runners=2,
            wait_priority=10,
            queue_weight=1.0,
            queue_weight_explicit=True,
            run_started=False,
        ),
        _record("/idle", requested_at=None, run_started=False),
    ]
    assert records[-1].agent_meta is not None
    object.__setattr__(records[-1].agent_meta, "model", "idle-model")
    object.__setattr__(records[-1].agent_meta, "llm_provider", "grok")
    report = _report_from_records(records)
    view = capacity_view(report)

    holder = next(row for row in view.charged if row.artifact_dir == "/holder")
    assert holder.model == CapacityModelIdentity(
        model="opus", provider="claude", effort="xhigh"
    )
    assert holder.role is None

    (rider,) = view.riders
    assert rider.model is not None
    assert rider.model.model == "rider-model"
    assert rider.model.provider == "codex"
    assert rider.role is None

    (queued,) = view.queued
    assert queued.model is not None
    assert queued.model.model == "queued-model"
    assert queued.model.planned is True
    assert queued.role is None

    groups = [g for g in view.waiting_groups if g.reason_code == "not_started"]
    assert groups
    index = groups[0].member_artifact_dirs.index("/idle")
    assert groups[0].member_models[index] == CapacityModelIdentity(
        model="idle-model", provider="grok"
    )
    assert groups[0].member_roles[index] is None


def test_attention_member_carries_model_and_unknown_carries_none() -> None:
    bad = _model_record("/invalid", model="opus", provider="claude")
    assert bad.agent_meta is not None
    object.__setattr__(bad.agent_meta, "queue_weight_invalid", True)
    view = capacity_view(_report_from_records([bad]))
    groups = [g for g in view.attention_groups if g.reason_code == "invalid_weight"]
    assert groups
    index = groups[0].member_artifact_dirs.index("/invalid")
    assert groups[0].member_models[index] == CapacityModelIdentity(
        model="opus", provider="claude"
    )
    assert groups[0].member_roles[index] is None
    assert view.admission_blocked is True


def test_collision_qualifies_shared_slugs() -> None:
    records = [
        _model_record("/a", model="opus", provider="claude"),
        _model_record("/b", model="opus", provider="codex"),
        _model_record("/c", model="sonnet", provider="claude"),
    ]
    view = capacity_view(_report_from_records(records))
    by_dir = {row.artifact_dir: row for row in view.charged}
    assert by_dir["/a"].model is not None
    assert by_dir["/a"].model.qualified is True
    assert by_dir["/a"].model.slug == "claude/opus"
    assert by_dir["/b"].model is not None
    assert by_dir["/b"].model.slug == "codex/opus"
    assert by_dir["/c"].model is not None
    assert by_dir["/c"].model.qualified is False
    assert by_dir["/c"].model.slug == "sonnet"


def test_explicit_zero_llm_worker_is_worker() -> None:
    record = _model_record(
        "/w0",
        agent_role="worker",
        model="opus",
        provider="claude",
        queue_weight=0.0,
        queue_weight_explicit=True,
    )
    view = capacity_view(_report_from_records([record]))
    (row,) = view.zero_weight
    assert row.kind == "worker"
    assert row.model is not None
    assert row.model.model == "opus"
    assert row.role is None


def test_compact_token_truncation_keeps_effort_and_mark() -> None:
    identity = CapacityModelIdentity(
        model="averylongmodelname",
        provider="claude",
        effort="xhigh",
        advisory_severity="warning",
    )
    token = compact_model_token(identity, max_cells=8)
    assert token.plain.endswith("@xhigh ⚠")
    assert "…" in token.plain
    assert len(token.plain) < len("averylongmodelname@xhigh ⚠")


def test_compact_token_planned_uses_recessive_styling() -> None:
    identity = CapacityModelIdentity(model="opus", provider="claude", effort="xhigh")
    plain_token = compact_model_token(identity)
    planned_token = compact_model_token(identity, planned=True)
    assert planned_token.style is not None
    assert planned_token.spans
    assert all(
        str(span.style) == str(planned_token.style) for span in planned_token.spans
    )
    assert str(plain_token.style) != str(plain_token.spans[0].style)


def test_compact_token_qualified_slug_and_light_theme() -> None:
    identity = CapacityModelIdentity(model="opus", provider="claude", qualified=True)
    assert compact_model_token(identity).plain == "claude/opus"
    light = compact_model_token(identity, dark=False)
    secondary = provider_style_for("claude").secondary_style
    assert str(light.style) == secondary

    unknown = compact_model_token(None)
    assert unknown.plain == "—"
    assert unknown.style == "dim"

    assert compact_model_token(identity, show_effort=False).plain == "claude/opus"


def test_compact_token_info_advisory_stays_off_rows() -> None:
    identity = CapacityModelIdentity(
        model="opus", provider="claude", advisory_severity="info"
    )
    assert compact_model_token(identity).plain == "opus"


def test_recorded_value_text_matches_model_value_text() -> None:
    resolved = model_value_text("opus", "claude", "xhigh", "medium")
    recorded = recorded_model_value_text("opus", "claude", "xhigh", "medium", None)
    assert resolved is not None and recorded is not None
    assert resolved.plain == recorded.plain
    assert [(s.start, s.end, str(s.style)) for s in resolved.spans] == [
        (s.start, s.end, str(s.style)) for s in recorded.spans
    ]


def test_recorded_value_text_passes_packed_values_through() -> None:
    recorded = recorded_model_value_text("claude/opus", "claude")
    assert recorded is not None
    assert recorded.plain == "CLAUDE(claude/opus)"


def test_recorded_value_text_advisory_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.llm_provider.registry.model_advisory_for",
        lambda model: {"severity": "warning"},
    )
    resolved = model_value_text("opus", "claude", "xhigh")
    recorded = recorded_model_value_text("opus", "claude", "xhigh", None, "warning")
    assert resolved is not None and recorded is not None
    assert resolved.plain == recorded.plain == "CLAUDE(opus) ⚠ @ xhigh"


def test_middle_truncate_matches_renderer_contract() -> None:
    assert middle_truncate("abcdefghij", 10) == "abcdefghij"
    assert middle_truncate("abcdefghij", 7) == "abc…hij"
    assert middle_truncate("abcdefghij", 1) == "…"
    assert middle_truncate("abcdefghij", 0) == ""
