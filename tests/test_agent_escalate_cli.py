"""Parser and handler tests for ``sase agent escalate``."""

from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.agents.cli_escalate import handle_agents_escalate
from sase.agent.escalation_voluntary import VoluntaryStagedDecision
from sase.main.parser import create_parser
from tests.main.parser_help_helpers import (
    assert_metavar_option_documented,
    flat_help,
    parser_for,
)


def _parse(argv: list[str]) -> argparse.Namespace:
    return create_parser().parse_args(argv)


def test_escalate_parser_parses_all_options() -> None:
    args = _parse(
        [
            "agent",
            "escalate",
            "-r",
            "need a stronger model",
            "-q",
            '[{"question": "Ship it?"}]',
            "-j",
        ]
    )
    assert args.agent_subcommand == "escalate"
    assert args.reason == "need a stronger model"
    assert args.questions == '[{"question": "Ship it?"}]'
    assert args.plan is None
    assert args.json is True


def test_escalate_parser_accepts_plan_payload() -> None:
    args = _parse(["agent", "escalate", "-r", "carry it up", "-p", "plan.md"])
    assert args.plan == "plan.md"
    assert args.questions is None


def test_escalate_parser_requires_reason() -> None:
    with pytest.raises(SystemExit):
        _parse(["agent", "escalate"])


def test_escalate_help_documents_sorted_options() -> None:
    escalate_help = flat_help(parser_for(("sase", "agent", "escalate")).format_help())
    # No-metavar flags render the same on every Python; metavar options do
    # not: 3.12 prints "-p FILE, --plan FILE" where 3.13+ prints
    # "-p, --plan FILE". Accept both renderings via the shared helper.
    assert "-j, --json" in escalate_help
    assert_metavar_option_documented(escalate_help, "-p", "--plan", "FILE")
    assert_metavar_option_documented(escalate_help, "-q", "--questions", "JSON")
    assert_metavar_option_documented(escalate_help, "-r", "--reason", "TEXT")
    option_patterns = [
        r"-j, --json",
        r"-p(?: FILE)?, --plan FILE",
        r"-q(?: JSON)?, --questions JSON",
        r"-r(?: TEXT)?, --reason TEXT",
    ]
    positions = []
    for pattern in option_patterns:
        match = re.search(pattern, escalate_help)
        assert match is not None, pattern
        positions.append(match.start())
    assert positions == sorted(positions)


def _install_staging(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    decision: VoluntaryStagedDecision,
    *,
    write_error: Exception | None = None,
) -> dict[str, Any]:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(exist_ok=True)
    calls: dict[str, Any] = {"writes": []}
    monkeypatch.setattr(
        "sase.agent.pending_handoff_write.handoff_guard",
        lambda command: str(artifacts),
    )
    monkeypatch.setattr(
        "sase.agent.staged_handoff.acquire_staging_reservation",
        lambda artifacts_dir, command: "res-1",
    )
    monkeypatch.setattr(
        "sase.agent.staged_handoff.release_staging_reservation",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        "sase.agent.escalation_voluntary.stage_voluntary_handoff",
        lambda **kwargs: decision,
    )

    def fake_write(record: dict, **kwargs: Any) -> None:
        if write_error is not None:
            raise write_error
        calls["writes"].append(record)

    monkeypatch.setattr("sase.agent.staged_handoff.write_staged_handoff", fake_write)
    return calls


def _args(**overrides: Any) -> argparse.Namespace:
    values: dict[str, Any] = {
        "reason": "need a stronger model",
        "questions": None,
        "plan": None,
        "json": False,
    }
    values.update(overrides)
    return SimpleNamespace(**values)  # type: ignore[return-value]


def test_escalate_handler_stages_pipe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    record = {
        "kind": "pipe",
        "staged_id": "staged-1",
        "payload": {
            "reason": "need a stronger model",
            "model": "claude/opus@xhigh",
            "escalation": {
                "incident_id": "inc-1",
                "trigger": "voluntary",
                "to_rung": "@xlarge",
                "concrete": "claude/opus@xhigh",
                "provider_switched": False,
            },
        },
    }
    calls = _install_staging(
        monkeypatch,
        tmp_path,
        VoluntaryStagedDecision(
            record=record,
            message="Staged escalation to @xlarge (voluntary). Finish with /sase_final.",
            outcome="escalate",
        ),
    )
    assert handle_agents_escalate(_args()) == 0
    assert calls["writes"] == [record]
    assert "Staged escalation to @xlarge" in capsys.readouterr().out


def test_escalate_handler_json_envelope(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    record = {
        "kind": "pipe",
        "staged_id": "staged-1",
        "payload": {
            "reason": "need a stronger model",
            "escalation": {
                "incident_id": "inc-1",
                "trigger": "voluntary",
                "to_rung": "@xlarge",
                "concrete": "claude/opus@xhigh",
                "provider_switched": True,
            },
        },
    }
    _install_staging(
        monkeypatch,
        tmp_path,
        VoluntaryStagedDecision(
            record=record,
            message="Staged escalation to @xlarge (voluntary). Finish with /sase_final.",
            outcome="escalate",
        ),
    )
    assert handle_agents_escalate(_args(json=True)) == 0
    envelope = json.loads(capsys.readouterr().out)
    assert envelope["schema_version"] == 1
    assert envelope["ok"] is True
    assert envelope["staged"] is True
    assert envelope["outcome"] == "escalate"
    assert envelope["to_rung"] == "@xlarge"
    assert envelope["concrete"] == "claude/opus@xhigh"
    assert envelope["provider_switched"] is True
    assert envelope["incident_id"] == "inc-1"


def test_escalate_handler_refuses_at_top_rung(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    _install_staging(
        monkeypatch,
        tmp_path,
        VoluntaryStagedDecision(
            record=None,
            message="Already at or above the top rung (@xlarge); ask with `/sase_questions` instead of escalating.",
            outcome="refuse",
            reason="at or above floor",
        ),
    )
    assert handle_agents_escalate(_args()) == 2
    assert "/sase_questions" in capsys.readouterr().err


def test_escalate_handler_fail_open_exits_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    _install_staging(
        monkeypatch,
        tmp_path,
        VoluntaryStagedDecision(
            record=None,
            message="escalation unavailable: session escalation budget spent",
            outcome="fail_open",
            reason="session escalation budget spent",
        ),
    )
    assert handle_agents_escalate(_args()) == 1
    assert "escalation unavailable" in capsys.readouterr().err


def test_escalate_handler_rejects_both_payloads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(exist_ok=True)
    monkeypatch.setattr(
        "sase.agent.pending_handoff_write.handoff_guard",
        lambda command: str(artifacts),
    )
    assert (
        handle_agents_escalate(_args(questions='[{"question": "Q?"}]', plan="plan.md"))
        == 2
    )
    assert "mutually exclusive" in capsys.readouterr().err


def test_escalate_handler_rejects_invalid_json(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    _install_staging(
        monkeypatch,
        tmp_path,
        VoluntaryStagedDecision(record=None, message="unused", outcome="escalate"),
    )
    assert handle_agents_escalate(_args(questions="not json")) == 1
    assert "Invalid JSON" in capsys.readouterr().err


def test_escalate_handler_rejects_missing_plan_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture
) -> None:
    _install_staging(
        monkeypatch,
        tmp_path,
        VoluntaryStagedDecision(record=None, message="unused", outcome="escalate"),
    )
    assert handle_agents_escalate(_args(plan="no-such-plan.md")) == 1
    assert "plan file not found" in capsys.readouterr().err
