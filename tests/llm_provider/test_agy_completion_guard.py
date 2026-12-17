"""Agy completion guard: no automatic retry after declaration or staged handoff."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sase.agent.staged_handoff import (
    STAGED_HANDOFF_FILENAME,
    build_plan_staged_record,
    write_staged_handoff,
)
from sase.llm_provider._subprocess_agy import AgyCycleResult, _agy_version
from sase.llm_provider.agy import AgyProvider
from sase.llm_provider.types import LLMInvocationError

from ._agy_completion_guard_helpers import (
    cycle_usage,
    guard_entries,
    incident_lines,
    pending_progress,
    run_parser_lines,
    tool_records,
)


@pytest.fixture(autouse=True)
def _clear_agy_version_cache():
    _agy_version.cache_clear()
    yield
    _agy_version.cache_clear()


def test_agy_completion_guard_returns_after_fresh_declaration_with_pending_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Incident reproduction: pending + ERROR + success still ends the turn."""
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )
    distinctive = "Recommendation: use plan B for the 202612 research follow-up."
    submission = tmp_path / "final_submission.json"
    calls = {"n": 0}

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        calls["n"] += 1
        assert calls["n"] == 1, "guard must suppress the second launch"
        parsed = run_parser_lines(incident_lines(distinctive), tmp_path)
        # Atomically create the submission during the first cycle.
        tmp_file = tmp_path / "final_submission.json.tmp"
        tmp_file.write_text("{}", encoding="utf-8")
        os.replace(tmp_file, submission)
        before = submission.read_bytes()
        result = AgyCycleResult(
            content=parsed.content,
            stderr=parsed.stderr,
            return_code=0,
            usage=dict(parsed.usage or {}),
            conversation_id=parsed.conversation_id,
            progress=parsed.progress,
        )
        assert result.progress is not None and result.progress.no_progress
        _fake_run._before = before  # type: ignore[attr-defined]
        return result

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke(
            "review", model_tier="large", suppress_output=True
        )

    assert calls["n"] == 1
    assert result.content == distinctive
    assert result.usage is not None and result.usage["input_tokens"] == 7
    assert submission.read_bytes() == _fake_run._before  # type: ignore[attr-defined]
    entries = guard_entries(tmp_path)
    assert len(entries) == 1
    assert entries[0]["reason"] == "accepted_declaration_after_no_progress"
    records = tool_records(tmp_path)
    interrupted = [r for r in records if r.get("status") == "interrupted"]
    assert len(interrupted) == 2


def test_agy_completion_guard_single_unmatched_command_still_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only one pending command: the parser fix alone cannot mask the retry bug."""
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )
    distinctive = "Single pending command still ends the turn."
    lines = [
        json.dumps({"event": "init", "conversation_id": "c-1", "init": {"model": "m"}}),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 9,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {"parameters": {"CommandLine": "sleep 30"}},
                },
            }
        ),
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "c-1",
                    "status": "SUCCESS",
                    "response": distinctive,
                    "usage": {"input_tokens": 5, "output_tokens": 6},
                },
            }
        ),
    ]
    calls = {"n": 0}

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        calls["n"] += 1
        parsed = run_parser_lines(lines, tmp_path)
        (tmp_path / "final_submission.json").write_text("{}", encoding="utf-8")
        assert parsed.progress is not None and parsed.progress.no_progress
        return AgyCycleResult(
            content=parsed.content,
            stderr=parsed.stderr,
            return_code=0,
            usage=dict(parsed.usage or {}),
            conversation_id=parsed.conversation_id,
            progress=parsed.progress,
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke(
            "review", model_tier="large", suppress_output=True
        )

    assert calls["n"] == 1
    assert result.content == distinctive
    entries = guard_entries(tmp_path)
    assert len(entries) == 1
    assert tool_records(tmp_path)


def test_agy_completion_guard_replaced_submission_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An atomically replaced submission counts as fresh."""
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )
    submission = tmp_path / "final_submission.json"
    submission.write_text('{"old": true}', encoding="utf-8")
    calls = {"n": 0}

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        calls["n"] += 1
        tmp_file = tmp_path / "final_submission.json.tmp"
        tmp_file.write_text('{"new": true}', encoding="utf-8")
        os.replace(tmp_file, submission)
        return AgyCycleResult(
            content="Planning to wait for background work.",
            stderr="",
            return_code=0,
            usage=cycle_usage(1, 2),
            conversation_id="c",
            progress=pending_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke(
            "review", model_tier="large", suppress_output=True
        )

    assert calls["n"] == 1
    assert result.content == "Planning to wait for background work."
    assert result.usage == cycle_usage(1, 2)
    assert json.loads(submission.read_text()) == {"new": True}
    assert guard_entries(tmp_path)[0]["reason"] == (
        "accepted_declaration_after_no_progress"
    )


def test_agy_completion_guard_valid_stage_alone_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A valid stage without any declaration still ends the turn."""
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )
    record = build_plan_staged_record(
        plan_file=str(tmp_path / "plan.md"),
        original_file=str(tmp_path / "scratch.md"),
        dirty_obligations_at_stage=[],
    )
    write_staged_handoff(record, artifacts_dir=str(tmp_path))

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        return AgyCycleResult(
            content="Plan staged.",
            stderr="",
            return_code=0,
            usage=cycle_usage(4, 5),
            conversation_id="c",
            progress=pending_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke("plan", model_tier="large", suppress_output=True)

    assert result.content == "Plan staged."
    assert result.usage == cycle_usage(4, 5)
    entries = guard_entries(tmp_path)
    assert len(entries) == 1
    assert entries[0]["reason"] == "staged_handoff_after_no_progress"


def test_agy_completion_guard_malformed_stage_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )
    path = tmp_path / STAGED_HANDOFF_FILENAME
    path.write_text("{", encoding="utf-8")

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        return AgyCycleResult(
            content="Plan staged.",
            stderr="",
            return_code=0,
            usage=cycle_usage(),
            conversation_id="c",
            progress=pending_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with (
        patch("sase.llm_provider._agy_invocation.provider_timer"),
        pytest.raises(LLMInvocationError, match="unreadable staged state"),
    ):
        AgyProvider().invoke("plan", model_tier="large", suppress_output=True)
    assert path.read_text(encoding="utf-8") == "{"


@pytest.mark.parametrize("with_stage", [True, False])
def test_agy_completion_guard_zero_budget_still_returns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_stage: bool
) -> None:
    """Zero budget never blocks host completion."""
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setenv("SASE_AGY_MAX_NO_PROGRESS_CONTINUATIONS", "0")
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )
    if with_stage:
        record = build_plan_staged_record(
            plan_file=str(tmp_path / "plan.md"),
            original_file=str(tmp_path / "scratch.md"),
            dirty_obligations_at_stage=[],
        )
        write_staged_handoff(record, artifacts_dir=str(tmp_path))
        expected_reason = "staged_handoff_after_no_progress"
    else:
        expected_reason = "accepted_declaration_after_no_progress"

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        if not with_stage:
            (tmp_path / "final_submission.json").write_text("{}", encoding="utf-8")
        return AgyCycleResult(
            content="Waiting on background work.",
            stderr="",
            return_code=0,
            usage=cycle_usage(2, 2),
            conversation_id="c",
            progress=pending_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke(
            "review", model_tier="large", suppress_output=True
        )

    assert result.content == "Waiting on background work."
    assert guard_entries(tmp_path)[0]["reason"] == expected_reason


def test_agy_completion_guard_empty_stdout_with_stage_returns_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )
    record = build_plan_staged_record(
        plan_file=str(tmp_path / "plan.md"),
        original_file=str(tmp_path / "scratch.md"),
        dirty_obligations_at_stage=[],
    )
    write_staged_handoff(record, artifacts_dir=str(tmp_path))

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        return AgyCycleResult(
            content="",
            stderr="",
            return_code=0,
            usage=cycle_usage(0, 0),
            conversation_id="c",
            progress=pending_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke(
            "review", model_tier="large", suppress_output=True
        )

    assert result.content == ""


def test_agy_completion_guard_legacy_fallback_stage_returns_none_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Text mode preserves the None-usage contract on the guard path."""
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: False,
    )
    record = build_plan_staged_record(
        plan_file=str(tmp_path / "plan.md"),
        original_file=str(tmp_path / "scratch.md"),
        dirty_obligations_at_stage=[],
    )
    write_staged_handoff(record, artifacts_dir=str(tmp_path))

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        return AgyCycleResult(
            content="I will wait for the background command.",
            stderr="",
            return_code=0,
            usage=None,
            conversation_id=None,
            progress=pending_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke(
            "review", model_tier="large", suppress_output=True
        )

    assert result.content == "I will wait for the background command."
    assert result.usage is None


# Keep the mock modules importable for fixture collection tooling.
__all__ = ["AgyProvider", "MagicMock"]
