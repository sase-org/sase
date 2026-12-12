"""Unconditional staging behavior for ``sase questions``."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from tests._legacy_handoff_markers import write_legacy_handoff_marker

from sase.agent.pending_handoff import QUESTIONS_PENDING_MARKER
from sase.agent.staged_handoff import (
    STAGED_HANDOFF_FILENAME,
    STAGING_RESERVATION_FILENAME,
)
from sase.main.questions_command_handler import handle_questions_command
from tests._rust_extension_module_helpers import override_rust_extension_bindings

_QUESTIONS = json.dumps(
    [{"question": "Pick one", "options": [{"label": "A"}, {"label": "B"}]}]
)


def _prepare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    return artifacts


def test_questions_stage_without_kill(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    artifacts = _prepare(tmp_path, monkeypatch)
    with (
        pytest.raises(SystemExit) as staged_exit,
    ):
        handle_questions_command(_QUESTIONS)

    assert staged_exit.value.code == 0
    assert not (artifacts / QUESTIONS_PENDING_MARKER).exists()
    assert not (artifacts / STAGING_RESERVATION_FILENAME).exists()
    record = json.loads(
        (artifacts / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "questions"
    assert record["successor_workspace"] == "inherit"
    assert record["carry_allowed"] is True
    assert record["payload"]["questions"][0]["question"] == "Pick one"
    output = capsys.readouterr().out
    assert output.startswith("Staged")
    assert "Nothing starts until this turn ends" in output
    assert "`/sase_final`" in output


def test_questions_stage_canonical_copy_metadata(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts = _prepare(tmp_path, monkeypatch)

    def normalize(value: list[object]) -> list[dict[str, str]]:
        result = []
        for item in value:
            if isinstance(item, str):
                result.append({"text": item.rstrip("\n")})
            else:
                assert isinstance(item, dict)
                canonical = {"text": item["text"].rstrip("\n")}
                if item.get("label") is not None:
                    canonical["label"] = item["label"].strip()
                result.append(canonical)
        return result

    override_rust_extension_bindings(monkeypatch, normalize_question_copy=normalize)
    payload = [
        {
            "question": "Where should the setting point?",
            "copy": [
                "/Users/bryan/.cargo\n",
                {"label": "Chrome", "text": "chrome://settings"},
            ],
        }
    ]
    with pytest.raises(SystemExit) as staged_exit:
        handle_questions_command(json.dumps(payload))

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["payload"]["questions"][0]["copy"] == [
        {"text": "/Users/bryan/.cargo"},
        {"text": "chrome://settings", "label": "Chrome"},
    ]


def test_invalid_copy_refuses_staging_with_question_relative_location(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    artifacts = _prepare(tmp_path, monkeypatch)

    def normalize(_value: object) -> None:
        raise ValueError(
            "invalid_question_copy: copy[3].text: contains control character U+001B"
        )

    override_rust_extension_bindings(monkeypatch, normalize_question_copy=normalize)
    payload = json.dumps([{"question": "Where?", "copy": ["bad"]}])
    with pytest.raises(SystemExit) as exit_info:
        handle_questions_command(payload)

    assert exit_info.value.code == 1
    assert not (artifacts / STAGED_HANDOFF_FILENAME).exists()
    assert not (artifacts / STAGING_RESERVATION_FILENAME).exists()
    assert (
        "Error: Invalid questions schema: question[0].copy[3].text:"
        in capsys.readouterr().err
    )


def test_invalid_json_releases_reservation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts = _prepare(tmp_path, monkeypatch)
    with (
        pytest.raises(SystemExit) as exc,
    ):
        handle_questions_command("{not-json")

    assert exc.value.code == 1
    assert not (artifacts / STAGING_RESERVATION_FILENAME).exists()
    assert not (artifacts / STAGED_HANDOFF_FILENAME).exists()


def test_accepted_declaration_refuses_before_questions_mutations(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts = _prepare(tmp_path, monkeypatch)
    with (
        patch(
            "sase.agent._staged_handoff_admission._has_accepted_current_final_submission",
            return_value=True,
        ),
        pytest.raises(SystemExit) as exc,
    ):
        handle_questions_command(_QUESTIONS)

    assert exc.value.code == 1
    assert not (artifacts / STAGING_RESERVATION_FILENAME).exists()
    assert not (artifacts / STAGED_HANDOFF_FILENAME).exists()


def test_existing_handoff_refuses_questions_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts = _prepare(tmp_path, monkeypatch)
    write_legacy_handoff_marker(
        QUESTIONS_PENDING_MARKER,
        {"questions": [{"question": "already pending"}]},
        artifacts_dir=str(artifacts),
    )
    with (
        pytest.raises(SystemExit) as exc,
    ):
        handle_questions_command(_QUESTIONS)

    assert exc.value.code == 1
    assert not (artifacts / STAGED_HANDOFF_FILENAME).exists()
    marker = json.loads(
        (artifacts / QUESTIONS_PENDING_MARKER).read_text(encoding="utf-8")
    )
    assert marker["questions"][0]["question"] == "already pending"


def _session_artifacts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    artifacts = _prepare(tmp_path, monkeypatch)
    (artifacts / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": "sess--code",
                "agent_session": "sess",
                "model": "sonnet",
                "llm_provider": "claude",
                "model_alias_trail": ["@medium"],
            }
        ),
        encoding="utf-8",
    )
    return artifacts


def _patch_question_escalation(
    monkeypatch: pytest.MonkeyPatch,
    *,
    decision: dict[str, object],
    reserved: dict[str, object] | None = None,
    events: list[dict[str, object]] | None = None,
) -> list[dict[str, object]]:
    recorded = events if events is not None else []

    class _Facts:
        policy = {"pipe_depth": 0, "ladder": [], "top_models": []}
        model_facts: dict[str, object] = {}
        alias_candidates: dict[str, tuple[str, ...]] = {}

        def decision_request(self, trigger: str) -> dict[str, str]:
            return {"trigger": trigger}

    def fake_apply(
        event: dict[str, object], current: dict[str, object] | None = None
    ) -> dict[str, object]:
        recorded.append(dict(event))
        incident = dict(current or {})
        incident.update(
            {
                "incident_id": event.get("incident_id") or incident.get("incident_id"),
                "state": {
                    "reserve": "reserved",
                    "fail_open": "fail_open",
                    "forward": "forwarded",
                    "launch": "launched",
                    "fail": "failed",
                    "resolve": "resolved",
                }.get(str(event.get("event")), "reserved"),
                "staged_identity": event.get("staged_identity")
                or incident.get("staged_identity"),
                "concrete": event.get("concrete") or incident.get("concrete"),
                "to_rung": event.get("to_rung") or incident.get("to_rung"),
                "from_rung": event.get("from_rung") or incident.get("from_rung"),
                "trigger": event.get("trigger")
                or incident.get("trigger")
                or "question",
                "payload": event.get("payload") or incident.get("payload") or {},
                "predecessor": event.get("predecessor") or incident.get("predecessor"),
                "provider_switched": event.get(
                    "provider_switched", incident.get("provider_switched", False)
                ),
            }
        )
        return {"incident": incident, "replayed": False}

    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.episode_key_for",
        lambda **kwargs: {
            "kind": "session_boundary",
            "session_id": kwargs["session_id"],
        },
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.incident_for_episode",
        lambda _key: reserved,
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.session_incident_count", lambda _sid: 0
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.apply_incident_event", fake_apply
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.escalation_decision",
        lambda _req: decision,
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_shared.capability_rank",
        lambda _req: {
            "rung": decision.get("from_rung") or "@medium",
            "resolved_concrete": "claude/sonnet@high",
        },
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_shared.capability_rung_wire_schema_version",
        lambda: 1,
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.gather_escalation_facts",
        lambda *_args, **_kwargs: _Facts(),
    )
    return recorded


def test_questions_below_floor_stages_pipe_not_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    artifacts = _session_artifacts(tmp_path, monkeypatch)
    events = _patch_question_escalation(
        monkeypatch,
        decision={
            "verdict": "escalate",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "concrete": "claude/opus@xhigh",
            "provider_switched": False,
            "policy_digest": "v1:test",
        },
    )
    with pytest.raises(SystemExit) as staged_exit:
        handle_questions_command(_QUESTIONS)

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "pipe"
    assert record["payload"]["name_token"] == "esc"
    assert record["payload"]["fresh"] is False
    assert record["payload"]["model"] == "claude/opus@xhigh"
    assert record["payload"]["escalation"]["to_rung"] == "@xlarge"
    assert record["payload"]["escalation"]["payload"]["asker_rank"]["rung"] == "@medium"
    assert (
        record["payload"]["escalation"]["payload"]["questions"][0]["options"][0][
            "label"
        ]
        == "A"
    )
    assert events and events[0]["event"] == "reserve"
    assert events[0]["staged_identity"] == record["staged_id"]
    output = capsys.readouterr().out
    assert "Staged escalation to @xlarge" in output
    assert "/sase_final" in output


def test_questions_at_floor_unchanged(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts = _session_artifacts(tmp_path, monkeypatch)
    _patch_question_escalation(
        monkeypatch,
        decision={"verdict": "proceed", "from_rung": "@xlarge", "policy_digest": "v1"},
    )
    with pytest.raises(SystemExit) as staged_exit:
        handle_questions_command(_QUESTIONS)

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "questions"
    assert "escalation_unavailable" not in record["payload"]
    assert record["payload"]["asker_rank"]["rung"] == "@xlarge"


@pytest.mark.parametrize(
    ("reason", "verdict"),
    [
        ("no floor candidate", "fail_open"),
        ("pipe chain full", "fail_open"),
        ("incident budget spent", "fail_open"),
    ],
)
def test_questions_fail_open_keeps_ordinary_gate(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
    verdict: str,
) -> None:
    artifacts = _session_artifacts(tmp_path, monkeypatch)
    _patch_question_escalation(
        monkeypatch,
        decision={"verdict": verdict, "reason": reason, "from_rung": "@medium"},
    )
    with pytest.raises(SystemExit) as staged_exit:
        handle_questions_command(_QUESTIONS)

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "questions"
    assert reason in record["payload"]["escalation_unavailable"]
    assert record["payload"]["questions"][0]["question"] == "Pick one"


def test_questions_pinned_exemption_proceeds(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts = _session_artifacts(tmp_path, monkeypatch)
    _patch_question_escalation(
        monkeypatch,
        decision={
            "verdict": "proceed",
            "pinned_exempt": True,
            "from_rung": "@medium",
            "policy_digest": "v1:pinned",
        },
    )
    with pytest.raises(SystemExit) as staged_exit:
        handle_questions_command(_QUESTIONS)

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "questions"
    assert record["payload"]["asker_rank"]["pinned_exempt"] is True


def test_questions_crash_after_reserve_replays_same_staged_id(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts = _session_artifacts(tmp_path, monkeypatch)
    staged_id = "11111111-1111-4111-8111-111111111111"
    reserved = {
        "incident_id": "inc-1",
        "state": "reserved",
        "staged_identity": staged_id,
        "concrete": "claude/opus@xhigh",
        "to_rung": "@xlarge",
        "from_rung": "@medium",
        "trigger": "question",
        "predecessor": "sess--code",
        "payload": {"questions_json": json.loads(_QUESTIONS)},
    }
    events = _patch_question_escalation(
        monkeypatch,
        decision={"verdict": "escalate", "concrete": "claude/opus@xhigh"},
        reserved=reserved,
    )
    with pytest.raises(SystemExit) as staged_exit:
        handle_questions_command(_QUESTIONS)

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "pipe"
    assert record["staged_id"] == staged_id
    assert events == []


def test_questions_copy_metadata_survives_escalation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts = _session_artifacts(tmp_path, monkeypatch)
    _patch_question_escalation(
        monkeypatch,
        decision={
            "verdict": "escalate",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "concrete": "claude/opus@xhigh",
        },
    )

    def normalize(value: list[object]) -> list[dict[str, str]]:
        result = []
        for item in value:
            if isinstance(item, str):
                result.append({"text": item.rstrip("\n")})
            else:
                assert isinstance(item, dict)
                canonical = {"text": item["text"].rstrip("\n")}
                if item.get("label") is not None:
                    canonical["label"] = item["label"].strip()
                result.append(canonical)
        return result

    override_rust_extension_bindings(monkeypatch, normalize_question_copy=normalize)
    payload = [
        {
            "question": "Where should the setting point?",
            "copy": [
                "/Users/bryan/.cargo\n",
                {"label": "Chrome", "text": "chrome://settings"},
            ],
        }
    ]
    with pytest.raises(SystemExit) as staged_exit:
        handle_questions_command(json.dumps(payload))

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "pipe"
    assert record["payload"]["escalation"]["payload"]["questions"][0]["copy"] == [
        {"text": "/Users/bryan/.cargo"},
        {"text": "chrome://settings", "label": "Chrome"},
    ]


def test_questions_auto_never_answers_at_floor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    artifacts = _session_artifacts(tmp_path, monkeypatch)
    monkeypatch.setenv("SASE_AUTO_APPROVE", "1")
    _patch_question_escalation(
        monkeypatch,
        decision={"verdict": "proceed", "from_rung": "@xlarge"},
    )
    with pytest.raises(SystemExit) as staged_exit:
        handle_questions_command(_QUESTIONS)

    assert staged_exit.value.code == 0
    record = json.loads(
        (artifacts / STAGED_HANDOFF_FILENAME).read_text(encoding="utf-8")
    )
    assert record["kind"] == "questions"
    assert record["payload"]["questions"][0]["question"] == "Pick one"


def test_questions_parser_accepts_forward_category() -> None:
    from sase.agent.escalation_stage import FORWARD_CATEGORIES
    from sase.main.parser import create_parser
    from tests.main.parser_help_helpers import parser_for

    parser = create_parser()
    args = parser.parse_args(["questions", "-F", "secret", _QUESTIONS])
    assert args.forward_category == "secret"
    help_text = parser_for(("sase", "questions")).format_help()
    assert "-F" in help_text
    assert "--forward-category" in help_text
    for category in FORWARD_CATEGORIES:
        assert category in help_text
    with pytest.raises(SystemExit):
        parser.parse_args(["questions", "-F", "not-a-category", _QUESTIONS])
