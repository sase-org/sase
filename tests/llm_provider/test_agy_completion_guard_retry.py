"""Agy completion guard: bounded retries, interrupts, and failure paths."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.agent.staged_handoff import (
    build_plan_staged_record,
    write_staged_handoff,
)
from sase.llm_provider._subprocess_agy import AgyCycleResult, _agy_version
from sase.llm_provider.agy import AgyProvider
from sase.llm_provider.types import LLMInvocationError

from ._agy_completion_guard_helpers import (
    cycle_usage,
    pending_progress,
    success_progress,
)


@pytest.fixture(autouse=True)
def _clear_agy_version_cache():
    _agy_version.cache_clear()
    yield
    _agy_version.cache_clear()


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
            usage=cycle_usage(7, 3),
            conversation_id="c1",
            progress=pending_progress(),
        ),
        AgyCycleResult(
            content="Done now.",
            stderr="",
            return_code=0,
            usage=cycle_usage(10, 5),
            conversation_id="c2",
            progress=success_progress(),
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
                usage=cycle_usage(1, 1),
                conversation_id="c1",
                progress=pending_progress(),
            )
        return AgyCycleResult(
            content="Done.",
            stderr="",
            return_code=0,
            usage=cycle_usage(2, 2),
            conversation_id="c2",
            progress=success_progress(),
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
                usage=cycle_usage(1, 1),
                conversation_id="c1",
                progress=pending_progress(),
            )
        return AgyCycleResult(
            content="Done after rejection.",
            stderr="",
            return_code=0,
            usage=cycle_usage(2, 2),
            conversation_id="c2",
            progress=success_progress(),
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
            usage=cycle_usage(),
            conversation_id="c",
            progress=pending_progress(),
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
                usage=cycle_usage(1, 1),
                conversation_id="c1",
                progress=pending_progress(),
            )
        return AgyCycleResult(
            content="Finished.",
            stderr="",
            return_code=0,
            usage=cycle_usage(2, 2),
            conversation_id="c2",
            progress=success_progress(),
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
            usage=cycle_usage(),
            conversation_id="c",
            progress=pending_progress(),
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
            usage=cycle_usage(),
            conversation_id="c",
            progress=None,
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with (
        patch("sase.llm_provider._agy_invocation.provider_timer"),
        pytest.raises(subprocess.CalledProcessError),
    ):
        AgyProvider().invoke("hi", model_tier="large", suppress_output=True)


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
            usage=cycle_usage(),
            conversation_id="c",
            progress=pending_progress(),
        )

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with (
        patch("sase.llm_provider._agy_invocation.provider_timer"),
        pytest.raises(LLMInvocationError, match="no-progress print-mode reply"),
    ):
        AgyProvider().invoke("hi", model_tier="large", suppress_output=True)
