"""Agy completion guard: no automatic retry after declaration or staged handoff."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sase.agent.staged_handoff import (
    STAGED_HANDOFF_FILENAME,
    build_plan_staged_record,
    write_staged_handoff,
)
from sase.llm_provider._subprocess_agy import (
    AgyCycleResult,
    AgyTurnProgress,
    _agy_version,
)
from sase.llm_provider._subprocess_agy_stream import stream_and_parse_agy_json_output
from sase.llm_provider._subprocess_agy_stream_events import process_agy_json_line
from sase.llm_provider._subprocess_agy_stream_state import AgyStreamState
from sase.llm_provider.agy import AgyProvider
from sase.llm_provider.types import LLMInvocationError


@pytest.fixture(autouse=True)
def _clear_agy_version_cache():
    _agy_version.cache_clear()
    yield
    _agy_version.cache_clear()


def _cycle_usage(input_tokens: int = 7, output_tokens: int = 3) -> dict[str, int]:
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 2,
    }


def _pending_progress(tool_use_count: int = 2) -> AgyTurnProgress:
    return AgyTurnProgress(
        no_progress=True,
        reason="stream_pending_run_command",
        tool_use_count=tool_use_count,
    )


def _success_progress(tool_use_count: int = 1) -> AgyTurnProgress:
    return AgyTurnProgress(
        no_progress=False, reason="stream_progress", tool_use_count=tool_use_count
    )


def _guard_entries(tmp_path: Path) -> list[dict]:
    path = tmp_path / "wait_guard_log.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _tool_records(tmp_path: Path) -> list[dict]:
    path = tmp_path / "tool_calls.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _run_parser_lines(lines: list[str], artifacts: Path, cwd: Path) -> object:
    script = cwd / "fake_agy_guard.py"
    script.write_text(
        "import sys\n"
        + "".join(f"sys.stdout.write({line!r} + chr(10))\n" for line in lines),
        encoding="utf-8",
    )
    process = subprocess.Popen(
        ["python3", str(script)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    assert process.stdout is not None
    return stream_and_parse_agy_json_output(process, suppress_output=True, cwd=str(cwd))


def _incident_lines(distinctive: str) -> list[str]:
    return [
        json.dumps(
            {"event": "init", "conversation_id": "c-inc", "init": {"model": "m"}}
        ),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 22,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {"parameters": {"CommandLine": "sleep 30"}},
                },
            }
        ),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 24,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {"parameters": {"CommandLine": "sleep 60"}},
                },
            }
        ),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 126,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {"parameters": {"Path": "/tmp/x"}},
                },
            }
        ),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 126,
                    "state": "ERROR",
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {"parameters": {"Path": "/tmp/x"}},
                },
            }
        ),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 130,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "tool_info": {"parameters": {"CommandLine": "echo hi"}},
                },
            }
        ),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 130,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "duration_seconds": 0.1,
                    "tool_info": {
                        "parameters": {"CommandLine": "echo hi"},
                        "output": "Command exited with code 0.\n\nhi\n",
                    },
                },
            }
        ),
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "c-inc",
                    "status": "SUCCESS",
                    "response": distinctive,
                    "usage": {"input_tokens": 7, "output_tokens": 3},
                },
            }
        ),
    ]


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
        parsed = _run_parser_lines(_incident_lines(distinctive), tmp_path, tmp_path)
        # Atomically create the submission during the first cycle.
        tmp_file = tmp_path / "final_submission.json.tmp"
        tmp_file.write_text("{}", encoding="utf-8")
        os.replace(tmp_file, submission)
        before = submission.read_bytes()
        result = AgyCycleResult(
            content=parsed.content,
            stderr=parsed.stderr,
            return_code=0,
            usage=dict(parsed.usage),
            conversation_id=parsed.conversation_id,
            progress=parsed.progress,
        )
        assert result.progress is not None and result.progress.no_progress
        result_before = before
        _fake_run._before = result_before  # type: ignore[attr-defined]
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
    entries = _guard_entries(tmp_path)
    assert len(entries) == 1
    assert entries[0]["reason"] == "accepted_declaration_after_no_progress"
    records = _tool_records(tmp_path)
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
        parsed = _run_parser_lines(lines, tmp_path, tmp_path)
        (tmp_path / "final_submission.json").write_text("{}", encoding="utf-8")
        assert parsed.progress is not None and parsed.progress.no_progress
        return AgyCycleResult(
            content=parsed.content,
            stderr=parsed.stderr,
            return_code=0,
            usage=dict(parsed.usage),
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
    entries = _guard_entries(tmp_path)
    assert len(entries) == 1
    assert _tool_records(tmp_path)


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
            usage=_cycle_usage(1, 2),
            conversation_id="c",
            progress=_pending_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke(
            "review", model_tier="large", suppress_output=True
        )

    assert calls["n"] == 1
    assert result.content == "Planning to wait for background work."
    assert result.usage == _cycle_usage(1, 2)
    assert json.loads(submission.read_text()) == {"new": True}
    assert _guard_entries(tmp_path)[0]["reason"] == (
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
            usage=_cycle_usage(4, 5),
            conversation_id="c",
            progress=_pending_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke("plan", model_tier="large", suppress_output=True)

    assert result.content == "Plan staged."
    assert result.usage == _cycle_usage(4, 5)
    entries = _guard_entries(tmp_path)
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
            usage=_cycle_usage(),
            conversation_id="c",
            progress=_pending_progress(),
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
            usage=_cycle_usage(2, 2),
            conversation_id="c",
            progress=_pending_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke(
            "review", model_tier="large", suppress_output=True
        )

    assert result.content == "Waiting on background work."
    assert _guard_entries(tmp_path)[0]["reason"] == expected_reason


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
            usage=_cycle_usage(0, 0),
            conversation_id="c",
            progress=_pending_progress(),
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
            progress=_pending_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke(
            "review", model_tier="large", suppress_output=True
        )

    assert result.content == "I will wait for the background command."
    assert result.usage is None


def test_agy_completion_guard_first_retry_then_acceptance_accumulates_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real retry without stage/declaration still accumulates usage."""
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.delenv("SASE_AGY_MAX_NO_PROGRESS_CONTINUATIONS", raising=False)
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )
    cycles = [
        AgyCycleResult(
            content="I will wait for background work.",
            stderr="",
            return_code=0,
            usage=_cycle_usage(7, 3),
            conversation_id="c1",
            progress=_pending_progress(),
        ),
        AgyCycleResult(
            content="Done now.",
            stderr="",
            return_code=0,
            usage=_cycle_usage(10, 5),
            conversation_id="c2",
            progress=_success_progress(),
        ),
    ]

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        assert cycles
        return cycles.pop(0)

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke("hi", model_tier="large", suppress_output=True)

    assert result.content == "Done now."
    assert result.usage is not None
    assert result.usage["input_tokens"] == 17
    assert result.usage["output_tokens"] == 8
    assert not cycles


def test_agy_completion_guard_unchanged_submission_still_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An old file from an earlier run must not suppress bounded recovery."""
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setenv("SASE_AGY_MAX_NO_PROGRESS_CONTINUATIONS", "1")
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )
    (tmp_path / "final_submission.json").write_text('{"old": true}', encoding="utf-8")
    calls = {"n": 0}

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        calls["n"] += 1
        if calls["n"] == 1:
            return AgyCycleResult(
                content="I will wait for background work.",
                stderr="",
                return_code=0,
                usage=_cycle_usage(1, 1),
                conversation_id="c1",
                progress=_pending_progress(),
            )
        return AgyCycleResult(
            content="Done.",
            stderr="",
            return_code=0,
            usage=_cycle_usage(2, 2),
            conversation_id="c2",
            progress=_success_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke("hi", model_tier="large", suppress_output=True)

    assert calls["n"] == 2
    assert result.content == "Done."


def test_agy_completion_guard_rejected_attempt_still_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deleted (rejected) submission leaves recovery intact."""
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setenv("SASE_AGY_MAX_NO_PROGRESS_CONTINUATIONS", "1")
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )
    (tmp_path / "final_submission.json").write_text('{"old": true}', encoding="utf-8")
    calls = {"n": 0}

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        calls["n"] += 1
        if calls["n"] == 1:
            (tmp_path / "final_submission.json").unlink(missing_ok=True)
            return AgyCycleResult(
                content="I will wait for background work.",
                stderr="",
                return_code=0,
                usage=_cycle_usage(1, 1),
                conversation_id="c1",
                progress=_pending_progress(),
            )
        return AgyCycleResult(
            content="Done after rejection.",
            stderr="",
            return_code=0,
            usage=_cycle_usage(2, 2),
            conversation_id="c2",
            progress=_success_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke("hi", model_tier="large", suppress_output=True)

    assert calls["n"] == 2
    assert result.content == "Done after rejection."


def test_agy_completion_guard_exhaustion_still_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setenv("SASE_AGY_MAX_NO_PROGRESS_CONTINUATIONS", "1")
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        return AgyCycleResult(
            content="I will wait for background work.",
            stderr="",
            return_code=0,
            usage=_cycle_usage(),
            conversation_id="c",
            progress=_pending_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with (
        patch("sase.llm_provider._agy_invocation.provider_timer"),
        pytest.raises(LLMInvocationError, match="no-progress print-mode reply"),
    ):
        AgyProvider().invoke("hi", model_tier="large", suppress_output=True)


def test_agy_completion_guard_interrupt_takes_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )
    provider = AgyProvider()
    calls = {"n": 0}

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        calls["n"] += 1
        if calls["n"] == 1:
            provider._pending_interrupt_message = "new user input"
            return AgyCycleResult(
                content="Partial; will wait.",
                stderr="",
                return_code=0,
                usage=_cycle_usage(1, 1),
                conversation_id="c1",
                progress=_pending_progress(),
            )
        return AgyCycleResult(
            content="Finished.",
            stderr="",
            return_code=0,
            usage=_cycle_usage(2, 2),
            conversation_id="c2",
            progress=_success_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = provider.invoke("start", model_tier="large", suppress_output=True)

    assert calls["n"] == 2
    assert result.content == "Partial; will wait.\n\nFinished."


def test_agy_completion_guard_nonzero_exit_keeps_existing_path(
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
            stderr="boom",
            return_code=1,
            usage=_cycle_usage(),
            conversation_id="c",
            progress=_pending_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with (
        patch("sase.llm_provider._agy_invocation.provider_timer"),
        pytest.raises(subprocess.CalledProcessError),
    ):
        AgyProvider().invoke("hi", model_tier="large", suppress_output=True)


def test_agy_completion_guard_failed_result_keeps_existing_path(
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
            stderr="[agy] result FAILED: RESOURCE_EXHAUSTED",
            return_code=0,
            usage=_cycle_usage(),
            conversation_id="c",
            progress=None,
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with (
        patch("sase.llm_provider._agy_invocation.provider_timer"),
        pytest.raises(subprocess.CalledProcessError),
    ):
        AgyProvider().invoke("hi", model_tier="large", suppress_output=True)


@pytest.mark.parametrize(
    ("with_active", "error_detail"),
    [(True, "disk full"), (True, ""), (False, "boom"), (False, "")],
)
def test_agy_stream_error_settles_tool_as_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    with_active: bool,
    error_detail: str,
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    state = AgyStreamState(suppress_output=True, cwd=str(tmp_path))
    state.conversation_id = "c"
    if with_active:
        process_agy_json_line(
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": 3,
                        "state": "ACTIVE",
                        "step_type": "tool",
                        "tool_name": "read_file",
                        "tool_info": {"parameters": {"Path": "/tmp/x"}},
                    },
                }
            ),
            state,
        )
    tool_info: dict[str, object] = {"parameters": {"Path": "/tmp/x"}}
    if error_detail:
        tool_info["error"] = error_detail
    process_agy_json_line(
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 3,
                    "state": "ERROR",
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": tool_info,
                },
            }
        ),
        state,
    )
    records = [
        json.loads(line)
        for line in (artifacts / "tool_calls.jsonl").read_text().splitlines()
    ]
    assert [r["event"] for r in records] == ["ToolUse", "ToolResult"]
    assert records[-1]["status"] == "failure"
    assert state.pending_tools == {}
    writer_errors = artifacts / "tool_calls_writer_errors.jsonl"
    if writer_errors.is_file():
        reasons = [
            json.loads(line)["reason"]
            for line in writer_errors.read_text().splitlines()
            if line.strip()
        ]
        assert "agy_tool_state_unknown" not in reasons


def test_agy_stream_error_does_not_leave_pending_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ERROR settles the tool, so a completed answer needs no extra call."""
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))
    monkeypatch.setenv("SASE_AGENT", "1")
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )
    lines = [
        json.dumps({"event": "init", "conversation_id": "c-e", "init": {"model": "m"}}),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "ACTIVE",
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {"parameters": {"Path": "/tmp/x"}},
                },
            }
        ),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "ERROR",
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {"parameters": {"Path": "/tmp/x"}},
                },
            }
        ),
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "c-e",
                    "status": "SUCCESS",
                    "response": "Recovered answer.",
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                },
            }
        ),
    ]
    calls = {"n": 0}

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        calls["n"] += 1
        parsed = _run_parser_lines(lines, tmp_path, tmp_path)
        assert parsed.progress is not None and not parsed.progress.no_progress
        return parsed

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke("hi", model_tier="large", suppress_output=True)

    assert calls["n"] == 1
    assert result.content == "Recovered answer."
    records = _tool_records(tmp_path)
    assert [r["event"] for r in records if r["tool_use_id"] == "c-e:1"] == [
        "ToolUse",
        "ToolResult",
    ]
    assert not [r for r in records if r.get("status") == "interrupted"]


def test_agy_stream_unknown_state_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    state = AgyStreamState(suppress_output=True, cwd=str(tmp_path))
    state.conversation_id = "c"
    process_agy_json_line(
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 5,
                    "state": "WEIRD",
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {"parameters": {"Path": "/tmp/x"}},
                },
            }
        ),
        state,
    )
    assert state.ignored_step_count == 1
    reasons = [
        json.loads(line)["reason"]
        for line in (artifacts / "tool_calls_writer_errors.jsonl")
        .read_text()
        .splitlines()
        if line.strip()
    ]
    assert "agy_tool_state_unknown" in reasons


def test_agy_completion_guard_no_artifacts_dir_still_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing artifacts directory cannot suppress bounded recovery."""
    monkeypatch.delenv("SASE_ARTIFACTS_DIR", raising=False)
    monkeypatch.setenv("SASE_AGY_MAX_NO_PROGRESS_CONTINUATIONS", "0")
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json",
        lambda _bin: True,
    )

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        del suppress_output, kwargs
        return AgyCycleResult(
            content="I will wait for background work.",
            stderr="",
            return_code=0,
            usage=_cycle_usage(),
            conversation_id="c",
            progress=_pending_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with (
        patch("sase.llm_provider._agy_invocation.provider_timer"),
        pytest.raises(LLMInvocationError, match="no-progress print-mode reply"),
    ):
        AgyProvider().invoke("hi", model_tier="large", suppress_output=True)


# Keep the mock modules importable for fixture collection tooling.
__all__ = ["AgyProvider", "MagicMock"]
