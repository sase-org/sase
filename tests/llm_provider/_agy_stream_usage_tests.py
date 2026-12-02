"""Usage accounting for the agy stream-json subprocess parser."""

from __future__ import annotations

import json
import subprocess
import textwrap
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.llm_provider._subprocess_agy import (
    AgyCycleResult,
    AgyTurnProgress,
    _agy_version,
)
from sase.llm_provider.agy import AgyProvider
from sase.llm_provider.retry_config import get_retry_config, is_retryable_error
from sase.llm_provider.usage_limit_config import detect_usage_limit

from ._agy_stream_helpers import (
    agent_response_line,
    cycle_usage,
    read_usage_artifact,
    result_line,
    run_stream_lines,
    step_usage,
)


@pytest.fixture(autouse=True)
def _clear_agy_version_cache():
    _agy_version.cache_clear()
    yield
    _agy_version.cache_clear()


def test_missing_result_keeps_step_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [
        json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "m"}}),
        agent_response_line(text="done", usage=step_usage()),
    ]
    content, _, _, usage = run_stream_lines(lines, tmp_path, monkeypatch)
    assert content == "done"
    assert usage["input_tokens"] == 7
    assert usage["output_tokens"] == 3
    assert usage["cache_read_input_tokens"] == 2
    artifact = read_usage_artifact(tmp_path)
    assert artifact["input_tokens"] == 7
    assert artifact["output_tokens"] == 3
    assert artifact["cache_read_input_tokens"] == 2


def test_result_without_usage_keeps_step_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [
        json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "m"}}),
        agent_response_line(text="done", usage=step_usage()),
        result_line(response="done"),
    ]
    content, _, _, usage = run_stream_lines(lines, tmp_path, monkeypatch)
    assert content == "done"
    assert usage["input_tokens"] == 7
    assert usage["output_tokens"] == 3
    assert usage["cache_read_input_tokens"] == 2
    assert read_usage_artifact(tmp_path)["input_tokens"] == 7


def test_result_usage_is_authoritative_over_step_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [
        json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "m"}}),
        agent_response_line(text="done", usage=step_usage()),
        result_line(
            response="done",
            usage=step_usage(input_tokens=10, output_tokens=5, cache_read_tokens=4),
        ),
    ]
    _, _, _, usage = run_stream_lines(lines, tmp_path, monkeypatch)
    assert usage["input_tokens"] == 10
    assert usage["output_tokens"] == 5
    assert usage["cache_read_input_tokens"] == 4
    assert read_usage_artifact(tmp_path)["input_tokens"] == 10


def test_step_usage_counts_done_once_not_active_and_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = step_usage()
    lines = [
        json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "m"}}),
        agent_response_line(text="done", state="ACTIVE", usage=usage),
        agent_response_line(text="done", state="DONE", usage=usage),
    ]
    _, _, _, totals = run_stream_lines(lines, tmp_path, monkeypatch)
    assert totals["input_tokens"] == 7
    assert totals["output_tokens"] == 3
    assert totals["cache_read_input_tokens"] == 2


def test_agy_provider_accumulates_usage_across_continuation_cycles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json", lambda _bin: True
    )
    cycles = [
        AgyCycleResult(
            content="planning",
            stderr="",
            return_code=0,
            usage=cycle_usage(7, 3, 2),
            conversation_id="c1",
            progress=AgyTurnProgress(
                no_progress=True,
                reason="stream_pending_run_command",
                tool_use_count=1,
            ),
        ),
        AgyCycleResult(
            content="done",
            stderr="",
            return_code=0,
            usage=cycle_usage(10, 5, 4),
            conversation_id="c2",
            progress=AgyTurnProgress(
                no_progress=False, reason="stream_progress", tool_use_count=1
            ),
        ),
    ]

    def _fake_run(
        self: AgyProvider, args: list[str], suppress_output: bool, **kwargs: object
    ) -> AgyCycleResult:
        assert cycles, "unexpected extra cycle"
        return cycles.pop(0)

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke("hi", model_tier="large", suppress_output=True)
    assert result.content == "done"
    assert result.usage is not None
    assert result.usage["input_tokens"] == 17
    assert result.usage["output_tokens"] == 8
    assert result.usage["cache_read_input_tokens"] == 6
    assert not cycles


def test_agy_provider_raises_exit_zero_failed_result_for_retry_and_usage_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    fake_agy = tmp_path / "agy"
    fake_agy.write_text(
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json
            import sys
            if "--version" in sys.argv:
                print("agy version 1.5.21")
                raise SystemExit(0)
            print(json.dumps({
                "event": "init",
                "conversation_id": "c",
                "init": {"model": "m"},
            }), flush=True)
            print(json.dumps({
                "event": "result",
                "result": {
                    "conversation_id": "c",
                    "status": "FAILED",
                    "error": "RESOURCE_EXHAUSTED: quota exceeded",
                    "response": "",
                    "usage": {
                        "input_tokens": 7,
                        "output_tokens": 3,
                        "cache_read_tokens": 2,
                    },
                },
            }), flush=True)
            """
        ),
        encoding="utf-8",
    )
    fake_agy.chmod(0o755)
    monkeypatch.setenv("SASE_AGY_PATH", str(fake_agy))
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    monkeypatch.setattr(
        "sase.llm_provider._agy_invocation.agy_supports_stream_json", lambda _bin: True
    )
    with pytest.raises(subprocess.CalledProcessError) as exc_info:
        AgyProvider().invoke("prompt", model_tier="large", suppress_output=True)
    stderr = exc_info.value.stderr or ""
    assert exc_info.value.returncode == 0
    assert "[agy] result FAILED" in stderr
    assert "RESOURCE_EXHAUSTED" in stderr
    retry_config = get_retry_config("agy")
    assert retry_config is not None
    assert is_retryable_error(stderr, retry_config)
    assert detect_usage_limit("agy", stderr) is not None
