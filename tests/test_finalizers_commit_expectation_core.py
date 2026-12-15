"""Tests for the thin commit-expectation adapter over sase-core."""

from __future__ import annotations

from typing import Any

import pytest

from sase.core.rust import require_rust_binding
from sase.finalizers.commit_expectation_core import (
    COMMIT_EXPECTATION_STATUSES,
    COMMIT_EXPECTATION_WIRE_SCHEMA_VERSION,
    LOUD_NO_COMMIT_REASON_KINDS,
    NO_COMMIT_REASON_KINDS,
    CommitExpectationStatus,
    commit_expectation_status_from_dict,
    parse_no_commit_reason,
    project_session_commit_status,
)

_DETAIL = "the fix already landed in commit abc123 yesterday"


def _facts(**overrides: Any) -> dict[str, Any]:
    facts: dict[str, Any] = {
        "schema_version": COMMIT_EXPECTATION_WIRE_SCHEMA_VERSION,
        "mode": "required",
    }
    facts.update(overrides)
    return facts


def _marker(method: str = "create_commit", **overrides: Any) -> dict[str, Any]:
    marker: dict[str, Any] = {
        "method": method,
        "run_id": "run-1",
        "cwd": "/repo",
        "commit_sha": "a" * 40,
        "result": "a" * 40,
        "pushed": True,
    }
    marker.update(overrides)
    return marker


def test_schema_version_mirrors_the_core_binding() -> None:
    binding = require_rust_binding("commit_expectation_wire_schema_version")
    assert int(binding()) == COMMIT_EXPECTATION_WIRE_SCHEMA_VERSION


def test_classify_binding_rejects_sdd_commit_and_accepts_host_methods() -> None:
    classify = require_rust_binding("classify_qualifying_commit")
    assert classify(_marker("create_pull_request")) is True
    assert classify(_marker("sdd_commit")) is False
    assert classify(_marker(pushed=False)) is False
    assert classify(_marker(beads_sidecar=True)) is False


def test_parse_no_commit_reason_accepts_every_kind() -> None:
    for kind in NO_COMMIT_REASON_KINDS:
        check = parse_no_commit_reason(f"{kind}: {_DETAIL}")
        assert check.valid
        assert check.kind == kind
        assert check.detail == _DETAIL
        assert check.error_code is None


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        ("", "empty"),
        ("blocked waiting on approval", "missing_separator"),
        (f"skipped: {_DETAIL}", "unknown_kind"),
        ("already_done: n/a", "placeholder_detail"),
        ("blocked: <detail>", "placeholder_detail"),
        ("blocked: need approval", "short_detail"),
        ("blocked: " + "x" * 501, "long_detail"),
    ],
)
def test_parse_no_commit_reason_reports_typed_errors(raw: str, code: str) -> None:
    check = parse_no_commit_reason(raw)
    assert not check.valid
    assert check.kind is None
    assert check.error_code == code
    assert check.error


def test_qualifying_commit_settles_met_and_outranks_the_reason() -> None:
    status = project_session_commit_status(
        _facts(
            markers=[_marker(), _marker("sdd_commit", commit_sha="b" * 40)],
            no_commit_reason="garbage",
        )
    )
    assert status.status == "met"
    assert status.commit_count == 1
    assert not status.loud
    assert status.summary == "commit expectation met: 1 commit"


def test_sdd_commit_only_session_is_unexplained_and_loud() -> None:
    status = project_session_commit_status(_facts(markers=[_marker("sdd_commit")]))
    assert status.status == "unexplained"
    assert status.cause_code == "missing_reason"
    assert status.loud


def test_stopped_monitor_chain_is_unexplained_with_its_cause() -> None:
    status = project_session_commit_status(
        _facts(terminal="dead_chain", terminal_cause="--mon stopped")
    )
    assert status.status == "unexplained"
    assert status.cause == "ended at --mon stopped"
    assert status.summary == "NO COMMIT (unexplained): ended at --mon stopped"


def test_valid_reasons_explain_with_kind_loudness() -> None:
    for kind in NO_COMMIT_REASON_KINDS:
        status = project_session_commit_status(
            _facts(no_commit_reason=f"{kind}: {_DETAIL}")
        )
        assert status.status == "explained"
        assert status.reason_kind == kind
        assert status.detail == _DETAIL
        assert status.loud is (kind in LOUD_NO_COMMIT_REASON_KINDS)
        assert status.summary == f"NO COMMIT ({kind}): {_DETAIL}"


def test_assigned_bead_adjudication() -> None:
    contradicted = project_session_commit_status(
        _facts(
            no_commit_reason=f"blocked: {_DETAIL}",
            assigned_bead={
                "id": "sase-1.2",
                "state": "closed",
                "closed_by_session": True,
            },
        )
    )
    assert contradicted.status == "unexplained"
    assert contradicted.cause_code == "contradicted_reason"

    warned = project_session_commit_status(
        _facts(
            no_commit_reason=f"already_done: {_DETAIL}",
            assigned_bead={"id": "sase-1.2", "state": "open"},
        )
    )
    assert warned.status == "explained"
    assert len(warned.warnings) == 1
    assert "sase-1.2" in warned.warnings[0]


def test_quiet_statuses() -> None:
    cases = {
        "not_expected": _facts(mode="absent"),
        "pending": _facts(terminal="handoff_pending"),
        "optional_none": _facts(mode="optional"),
        "unavailable": _facts(evidence_errors=["commit_results.json unreadable"]),
        "met": _facts(upheld_deferrals=[{"reason": "repair_handoff"}]),
    }
    for expected, facts in cases.items():
        status = project_session_commit_status(facts)
        assert status.status == expected
        assert status.status in COMMIT_EXPECTATION_STATUSES
        assert not status.loud


def test_invalid_facts_raise_value_error() -> None:
    with pytest.raises(ValueError):
        project_session_commit_status(_facts(schema_version=99))
    with pytest.raises(ValueError):
        project_session_commit_status(_facts(surprise=True))


def test_status_round_trips_through_its_persisted_wire() -> None:
    status = project_session_commit_status(
        _facts(no_commit_reason=f"incomplete: {_DETAIL}")
    )
    assert status.wire["status"] == "explained"
    restored = commit_expectation_status_from_dict(status.wire)
    assert restored == status
    assert isinstance(restored, CommitExpectationStatus)


def test_status_from_dict_rejects_unknown_status_and_bad_warnings() -> None:
    base = {"status": "met", "mode": "required", "loud": False, "summary": ""}
    with pytest.raises(ValueError):
        commit_expectation_status_from_dict({**base, "status": "bogus"})
    with pytest.raises(ValueError):
        commit_expectation_status_from_dict({**base, "warnings": "oops"})
    assert commit_expectation_status_from_dict(base).warnings == ()
