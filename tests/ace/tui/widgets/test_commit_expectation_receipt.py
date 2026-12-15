"""The ⊛ FINAL receipt's commit-expectation line (epic sase-1yu, phase sase-1yu.5)."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets.prompt_panel._agent_finalizer_receipt import (
    finalizer_receipt_text,
)
from sase.core.agent_scan_wire_markers import finalizer_status_from_mapping
from sase.feature_flags import override_flags
from sase.finalizers.commit_expectation_settlement import (
    COMMIT_EXPECTATION_STATUS_FILENAME,
)

_SETTLED = {
    "schema_version": 1,
    "phase": "settled",
    "status": "success",
    "instances": [{"id": "commit", "status": "success", "headline": "clean"}],
}


def _phase(tmp_path: Path, record: dict[str, Any] | None) -> Agent:
    artifacts = tmp_path / "20261215120000"
    artifacts.mkdir()
    if record is not None:
        payload = {
            "schema_version": 1,
            "mode": "required",
            "loud": False,
            "summary": "",
            **record,
            "settlement": {"schema_version": 1, "assignment_id": "a" * 32},
        }
        (artifacts / COMMIT_EXPECTATION_STATUS_FILENAME).write_text(
            json.dumps(payload), encoding="utf-8"
        )
    agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="demo-code",
        project_file="/tmp/p.sase",
        status="DONE",
        start_time=datetime(2026, 12, 15, 12, 0, 0),
        raw_suffix="20261215120000",
        artifacts_dir=str(artifacts),
    )
    agent.finalizer_status = finalizer_status_from_mapping(_SETTLED)
    return agent


def _receipt_plain(phase: Agent) -> str:
    receipt = finalizer_receipt_text(phase)
    assert receipt is not None
    return receipt.plain


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        (
            {
                "status": "explained",
                "loud": True,
                "reason_kind": "blocked",
                "detail": "needs sudo for the package",
            },
            "⚠ NO COMMIT (blocked): needs sudo for the package",
        ),
        (
            {"status": "unexplained", "loud": True, "cause": "ended at --mon stopped"},
            "⚠ NO COMMIT (unexplained): ended at --mon stopped",
        ),
        (
            {
                "status": "explained",
                "reason_kind": "no_change_needed",
                "detail": "the bug does not reproduce on master",
            },
            "○ NO COMMIT (no_change_needed): the bug does not reproduce on master",
        ),
        ({"status": "optional_none", "mode": "optional"}, "○ no commit (optional)"),
        (
            {"status": "unavailable", "error": "bad json"},
            "○ commit expectation unavailable · bad json",
        ),
    ],
)
def test_receipt_shows_no_commit_outcomes(
    tmp_path: Path, record: dict[str, Any], expected: str
) -> None:
    with override_flags(expected_commit_policy=True):
        plain = _receipt_plain(_phase(tmp_path, record))

    assert expected in plain


@pytest.mark.parametrize(
    "record",
    [
        {"status": "met", "commit_count": 1},
        {"status": "pending"},
        None,
    ],
)
def test_receipt_stays_quiet_for_met_pending_and_unstamped(
    tmp_path: Path, record: dict[str, Any] | None
) -> None:
    with override_flags(expected_commit_policy=True):
        plain = _receipt_plain(_phase(tmp_path, record))

    assert "commit expectation" not in plain
    assert "no commit" not in plain.lower()
    assert "⚠" not in plain and "○" not in plain


def test_receipt_ignores_records_with_the_flag_off(tmp_path: Path) -> None:
    record = {"status": "unexplained", "loud": True, "cause": "ended at --mon stopped"}

    with override_flags(expected_commit_policy=False):
        plain = _receipt_plain(_phase(tmp_path, record))

    assert "NO COMMIT" not in plain
