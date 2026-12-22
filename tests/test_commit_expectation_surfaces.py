"""Commit-expectation text surfaces: shared line, ``sase final status``, ``agent show``."""

from __future__ import annotations

import argparse
import io
import json
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console

from sase.agent.names import NamedAgent
from sase.agents import cli_show
from sase.core.agent_artifact_paths import canonical_agent_artifact_path
from sase.core.finalizer_run_view import FinalizerNodeView
from sase.finalizers import _commit_expectation_settle as settle_engine
from sase.finalizers._commit_expectation_settle import settle_commit_expectation
from sase.finalizers.cli import handle_final_status
from sase.finalizers.cli_status import _render_status_pretty
from sase.finalizers.commit_expectation_core import commit_expectation_status_from_dict
from sase.finalizers.commit_expectation_settlement import (
    CommitExpectationRecord,
    read_commit_expectation_record,
)
from sase.finalizers.commit_expectation_surfaces import (
    TONE_LOUD,
    TONE_NEUTRAL,
    TONE_QUIET,
    commit_expectation_json,
    commit_expectation_line,
    commit_expectation_tone,
)

PROJECT = "proj"
ASSIGNMENT = "f" * 32
BLOCKED = "blocked: the migration needs sudo to install the system package"


@pytest.fixture(autouse=True)
def _no_sdd_beads_dir(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SASE_SDD_BEADS_DIR", raising=False)
    monkeypatch.setattr(settle_engine, "_publish_settled_outcome", lambda _root: None)


def _record(**wire: Any) -> CommitExpectationRecord:
    payload: dict[str, Any] = {
        "schema_version": 1,
        "mode": "required",
        "loud": False,
        "summary": "",
    }
    payload.update(wire)
    return CommitExpectationRecord(
        status=commit_expectation_status_from_dict(payload),
        assignment_id=ASSIGNMENT,
        project=PROJECT,
        terminal="settled",
        terminal_cause=None,
        settled_at="2026-12-15T20:00:00Z",
        turn_artifacts_dirs=(),
        assigned_bead_id="sase-7.2",
        diagnostics=(),
    )


@pytest.mark.parametrize(
    ("wire", "line", "tone"),
    [
        ({"status": "met", "commit_count": 2}, "met · 2 commits", TONE_QUIET),
        (
            {"status": "met", "commit_count": 1, "deferral_count": 1},
            "met · 1 commit, 1 upheld deferral",
            TONE_QUIET,
        ),
        (
            {"status": "pending"},
            "pending · a later turn of this assignment settles it",
            TONE_QUIET,
        ),
        (
            {
                "status": "explained",
                "loud": True,
                "reason_kind": "blocked",
                "detail": "needs sudo",
            },
            "NO COMMIT (blocked): needs sudo",
            TONE_LOUD,
        ),
        (
            {
                "status": "explained",
                "reason_kind": "already_done",
                "detail": "landed in abc123",
                "warnings": ["assigned bead sase-7.2 is still open"],
            },
            "NO COMMIT (already_done): landed in abc123 — assigned bead sase-7.2 "
            "is still open",
            TONE_NEUTRAL,
        ),
        (
            {"status": "unexplained", "loud": True, "cause": "ended at --mon stopped"},
            "NO COMMIT (unexplained): ended at --mon stopped",
            TONE_LOUD,
        ),
        (
            {"status": "optional_none", "mode": "optional"},
            "no commit (optional)",
            TONE_NEUTRAL,
        ),
        (
            {"status": "unavailable", "error": "bad json"},
            "unavailable · bad json",
            TONE_NEUTRAL,
        ),
        ({"status": "not_expected", "mode": "absent"}, "not expected", TONE_QUIET),
    ],
)
def test_line_and_tone_per_status(wire: dict[str, Any], line: str, tone: str) -> None:
    record = _record(**wire)

    assert commit_expectation_line(record) == line
    assert commit_expectation_tone(record) == tone


def test_json_keeps_the_core_wire_and_adds_settlement_fields() -> None:
    record = _record(status="unexplained", loud=True, cause="ended at --mon stopped")

    payload = commit_expectation_json(record, artifacts_dir="/tmp/turn")

    assert payload["status"] == "unexplained" and payload["loud"] is True
    assert payload["line"] == "NO COMMIT (unexplained): ended at --mon stopped"
    assert payload["tone"] == TONE_LOUD
    assert payload["assignment_id"] == ASSIGNMENT
    assert payload["assigned_bead_id"] == "sase-7.2"
    assert payload["artifacts_dir"] == "/tmp/turn"


def _unsettled_turn(timestamp: str = "20261215120000") -> Path:
    """Return an unstamped turn with no settled commit-expectation record."""
    turn = canonical_agent_artifact_path(PROJECT, "ace-run", timestamp)
    turn.mkdir(parents=True)
    (turn / "agent_meta.json").write_text(
        json.dumps({"name": "sase-7.2"}), encoding="utf-8"
    )
    (turn / "finalizer_plan.json").write_text("{}", encoding="utf-8")
    assert settle_commit_expectation(turn, terminal="settled") is None
    return turn


def _blocked_turn(timestamp: str = "20261215120000") -> Path:
    turn = canonical_agent_artifact_path(PROJECT, "ace-run", timestamp)
    turn.mkdir(parents=True)
    meta = {
        "name": "sase-7.2",
        "commit_expectation": {
            "mode": "required",
            "source": "tag:work_phase_bead",
            "assignment_id": ASSIGNMENT,
            "inherited_from": None,
        },
        "output_variables": {"NO_COMMIT_REASON": BLOCKED},
    }
    (turn / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    (turn / "finalizer_plan.json").write_text("{}", encoding="utf-8")
    status = settle_commit_expectation(turn, terminal="settled")
    assert status is not None and status.status == "explained"
    return turn


def _sentinel_projection(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    sentinel: dict[str, Any] = {"schema_version": 1, "custom": ["x"]}
    monkeypatch.setattr(
        "sase.finalizers.cli_status.require_rust_binding",
        lambda _name: lambda _request: dict(sentinel),
    )
    return sentinel


def test_final_status_json_adds_the_commit_expectation_block(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    turn = _blocked_turn()
    sentinel = _sentinel_projection(monkeypatch)

    assert handle_final_status(artifacts_dir=str(turn), format_name="json") == 0

    payload = json.loads(capsys.readouterr().out)
    block = payload.pop("commit_expectation")
    assert payload == sentinel
    assert block["status"] == "explained"
    assert block["line"] == (
        "NO COMMIT (blocked): the migration needs sudo to install the system package"
    )
    assert block["artifacts_dir"] == str(turn)


def test_final_status_json_is_verbatim_without_a_settled_record(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    turn = _unsettled_turn()
    sentinel = _sentinel_projection(monkeypatch)

    assert handle_final_status(artifacts_dir=str(turn), format_name="json") == 0

    assert json.loads(capsys.readouterr().out) == sentinel


def test_final_status_pretty_renders_the_line() -> None:
    turn = _blocked_turn()
    record = read_commit_expectation_record(turn)
    assert record is not None
    buffer = io.StringIO()
    console = Console(file=buffer, width=160, force_terminal=False)
    view = FinalizerNodeView(schema_version=1, status="success", glyph="✓")

    _render_status_pretty(
        view, label="sase-7.2", console=console, commit_expectation=(turn, record)
    )

    output = buffer.getvalue()
    assert (
        "COMMIT EXPECTATION · NO COMMIT (blocked): the migration needs sudo" in output
    )
    assert f"settled by {turn.name}" in output


def _show(monkeypatch: pytest.MonkeyPatch, turn: Path) -> str:
    agent = NamedAgent(
        name="sase-7.2", artifacts_dir=str(turn), is_done=False, outcome=None
    )
    monkeypatch.setattr(cli_show, "find_named_agent", lambda _name: agent)
    monkeypatch.setenv("COLUMNS", "200")
    buffer = io.StringIO()
    monkeypatch.setattr(cli_show, "Console", lambda: Console(file=buffer, width=200))
    cli_show.handle_agents_show(argparse.Namespace(name="sase-7.2"))
    return buffer.getvalue()


def test_agent_show_prints_the_settled_line(monkeypatch: pytest.MonkeyPatch) -> None:
    turn = _blocked_turn()

    out = _show(monkeypatch, turn)

    assert "Commit expectation: NO COMMIT (blocked): the migration needs sudo" in out


def test_agent_show_omits_the_line_without_a_settled_record(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turn = _unsettled_turn()

    out = _show(monkeypatch, turn)

    assert "Commit expectation" not in out
