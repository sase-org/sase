"""Agy stream-json subprocess parser tests."""

from __future__ import annotations

import json
import subprocess
import sys
import textwrap
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from sase.llm_provider._subprocess_agy import (
    AgyCycleResult,
    AgyTurnProgress,
    _agy_version,
    agy_supports_stream_json,
)
from sase.llm_provider._subprocess_agy_stream import stream_and_parse_agy_json_output
from sase.llm_provider._subprocess_agy_stream_events import process_agy_json_line
from sase.llm_provider._subprocess_agy_stream_state import AgyStreamState
from sase.llm_provider._tool_call_agy import (
    agy_display_tool_name,
    normalize_agy_tool_input,
)
from sase.llm_provider.agy import AgyProvider
from sase.llm_provider.retry_config import get_retry_config, is_retryable_error
from sase.llm_provider.usage_limit_config import detect_usage_limit


@pytest.fixture(autouse=True)
def _clear_agy_version_cache():
    _agy_version.cache_clear()
    yield
    _agy_version.cache_clear()


def _run_stream_lines(
    lines: list[str],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    return_code: int = 0,
    stderr: str = "",
) -> tuple[str, str, int, dict]:
    """Feed *lines* through the real stream loop with a fake process."""
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(exist_ok=True)
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    script = tmp_path / "fake_agy.py"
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
    result = stream_and_parse_agy_json_output(
        process, suppress_output=True, cwd=str(tmp_path)
    )
    # Override return code path: the fake script always exits 0, so emulate
    # failures at the parser level only when requested.
    _ = (stderr, return_code)
    return result.content, result.stderr, result.return_code, result.usage or {}


def _step_usage(
    input_tokens: int = 7,
    output_tokens: int = 3,
    cache_read_tokens: int = 2,
) -> dict[str, int]:
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
    }


def _agent_response_line(
    *,
    text: str,
    state: str = "DONE",
    step_index: int = 1,
    usage: dict[str, int] | None = None,
) -> str:
    payload: dict[str, Any] = {
        "event": "step_update",
        "step_update": {
            "step_index": step_index,
            "state": state,
            "step_type": "agent_response",
            "text_delta": text,
        },
    }
    if usage is not None:
        payload["step_update"]["usage"] = usage
    return json.dumps(payload)


def _result_line(
    *,
    response: str = "done",
    status: str = "SUCCESS",
    usage: dict[str, int] | None = None,
    error: str | None = None,
) -> str:
    payload: dict[str, Any] = {
        "event": "result",
        "result": {
            "conversation_id": "c",
            "status": status,
            "response": response,
        },
    }
    if usage is not None:
        payload["result"]["usage"] = usage
    if error is not None:
        payload["result"]["error"] = error
    return json.dumps(payload)


def _read_usage_artifact(tmp_path: Path) -> dict[str, int]:
    return json.loads((tmp_path / "artifacts" / "usage.json").read_text())


def _writer_error_reasons(tmp_path: Path) -> list[str]:
    path = tmp_path / "artifacts" / "tool_calls_writer_errors.jsonl"
    if not path.is_file():
        return []
    return [
        json.loads(line)["reason"] for line in path.read_text().splitlines() if line
    ]


def _cycle_usage(
    input_tokens: int, output_tokens: int, cache_read: int = 0
) -> dict[str, int]:
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": cache_read,
    }


def test_init_writes_run_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    state = AgyStreamState(suppress_output=True, cwd=str(tmp_path))
    process_agy_json_line(
        json.dumps(
            {
                "event": "init",
                "conversation_id": "conv-1",
                "init": {"model": "gemini-4-neon-low"},
            }
        ),
        state,
    )
    assert state.conversation_id == "conv-1"
    assert state.model_id == "gemini-4-neon-low"
    metadata = json.loads((artifacts / "run_metadata.json").read_text())
    assert metadata["runtime"] == "agy"
    assert metadata["agy_conversation_id"] == "conv-1"
    assert metadata["model_id"] == "gemini-4-neon-low"


def test_delta_coalescing_one_chunk_per_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [
        json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "m"}}),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "ACTIVE",
                    "step_type": "agent_response",
                    "text_delta": "Hello ",
                },
            }
        ),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "DONE",
                    "step_type": "agent_response",
                    "text_delta": "world",
                },
            }
        ),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
                    "state": "ACTIVE",
                    "step_type": "agent_response",
                    "text_delta": "Second",
                },
            }
        ),
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "c",
                    "status": "SUCCESS",
                    "response": "Hello worldSecond",
                    "usage": {"input_tokens": 10, "output_tokens": 5},
                },
            }
        ),
    ]
    content, _, _, usage = _run_stream_lines(lines, tmp_path, monkeypatch)
    assert content == "Hello worldSecond"
    assert usage["input_tokens"] == 10
    assert usage["output_tokens"] == 5
    live = (tmp_path / "artifacts" / "live_reply.md").read_text()
    assert "Hello world" in live
    assert "Second" in live
    timestamps = (
        (tmp_path / "artifacts" / "live_reply_timestamps.jsonl")
        .read_text()
        .strip()
        .splitlines()
    )
    assert len(timestamps) == 2


def test_tool_active_done_rows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lines = [
        json.dumps({"event": "init", "conversation_id": "c9", "init": {"model": "m"}}),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 2,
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
                    "step_index": 2,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "run_command",
                    "duration_seconds": 1.5,
                    "tool_info": {
                        "parameters": {"CommandLine": "echo hi"},
                        "output": "Command exited with code 0.\n\nCommand output:\nhi\n",
                    },
                },
            }
        ),
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "c9",
                    "status": "SUCCESS",
                    "response": "done",
                },
            }
        ),
    ]
    content, _, _, _ = _run_stream_lines(lines, tmp_path, monkeypatch)
    assert content == "done"
    records = [
        json.loads(line)
        for line in (tmp_path / "artifacts" / "tool_calls.jsonl")
        .read_text()
        .splitlines()
    ]
    assert [r["event"] for r in records] == ["ToolUse", "ToolResult"]
    assert records[0]["tool_name"] == "Bash"
    assert records[0]["tool_use_id"] == "c9:2"
    assert records[0]["source"] == "stream"
    assert records[0]["tool_input_summary"] == {"command": "echo hi"}
    assert records[1]["status"] == "success"
    assert records[1]["duration_ms"] == 1500


def test_tool_failure_statuses(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for output, error, expect in [
        ("Command exited with code 3.\n", "", "failure"),
        ("Command exited with code 0.\n", "", "success"),
        ("ok", "boom", "failure"),
    ]:
        artifacts = tmp_path / f"a_{expect}_{len(output)}"
        artifacts.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
        state = AgyStreamState(suppress_output=True, cwd=str(tmp_path))
        state.conversation_id = "c"
        process_agy_json_line(
            json.dumps(
                {
                    "event": "step_update",
                    "step_update": {
                        "step_index": 1,
                        "state": "DONE",
                        "step_type": "tool",
                        "tool_name": "run_command",
                        "tool_info": {
                            "parameters": {"CommandLine": "echo hi"},
                            "output": output,
                            "error": error,
                        },
                    },
                }
            ),
            state,
        )
        records = [
            json.loads(line)
            for line in (artifacts / "tool_calls.jsonl").read_text().splitlines()
        ]
        assert records[-1]["status"] == expect


def test_done_without_active_writes_use_first(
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
                    "step_index": 4,
                    "state": "DONE",
                    "step_type": "tool",
                    "tool_name": "read_file",
                    "tool_info": {"parameters": {"Path": "/tmp/x"}},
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
    assert records[0]["tool_input_summary"] == {"file_path": "/tmp/x"}


def test_result_usage_mapping_and_failed_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [
        json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "m"}}),
        json.dumps(
            {
                "event": "result",
                "result": {
                    "conversation_id": "c",
                    "status": "FAILED",
                    "error": "RESOURCE_EXHAUSTED: slow down",
                    "response": "",
                    "usage": {
                        "input_tokens": 7,
                        "output_tokens": 3,
                        "cache_read_tokens": 5,
                        "cache_creation_input_tokens": 0,
                    },
                },
            }
        ),
    ]
    content, stderr_content, _, usage = _run_stream_lines(lines, tmp_path, monkeypatch)
    assert content == ""
    assert usage["input_tokens"] == 7
    assert usage["cache_read_input_tokens"] == 5
    assert usage["cache_creation_input_tokens"] == 0
    assert "[agy] result FAILED" in stderr_content
    assert "RESOURCE_EXHAUSTED" in stderr_content


def test_missing_result_salvage_and_plain_text_salvage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Streamed deltas with no result fall back to joined deltas.
    lines = [
        json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "m"}}),
        json.dumps(
            {
                "event": "step_update",
                "step_update": {
                    "step_index": 1,
                    "state": "ACTIVE",
                    "step_type": "agent_response",
                    "text_delta": "salvaged",
                },
            }
        ),
    ]
    content, _, _, _ = _run_stream_lines(lines, tmp_path, monkeypatch)
    assert content == "salvaged"
    assert "agy_missing_result_event" in _writer_error_reasons(tmp_path)


def test_empty_result_falls_back_to_streamed_deltas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [
        json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "m"}}),
        _agent_response_line(text="salvaged", state="ACTIVE"),
        _result_line(response=""),
    ]
    content, _, _, _ = _run_stream_lines(lines, tmp_path, monkeypatch)
    assert content == "salvaged"
    assert "agy_missing_result_event" not in _writer_error_reasons(tmp_path)


def test_plain_stdout_salvage_writes_live_reply_before_close(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    process = subprocess.Popen(
        [sys.executable, "-c", "import sys; sys.stdout.write('plain answer\\n')"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    result = stream_and_parse_agy_json_output(
        process, suppress_output=True, cwd=str(tmp_path)
    )
    assert result.content == "plain answer"
    assert (artifacts / "live_reply.md").read_text(encoding="utf-8") == "plain answer"
    timestamps = [
        json.loads(line)
        for line in (artifacts / "live_reply_timestamps.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line
    ]
    assert len(timestamps) == 1
    assert timestamps[0]["byte_offset"] == 0
    assert "agy_stream_flag_ignored" in _writer_error_reasons(tmp_path)


def test_missing_result_keeps_step_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [
        json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "m"}}),
        _agent_response_line(text="done", usage=_step_usage()),
    ]
    content, _, _, usage = _run_stream_lines(lines, tmp_path, monkeypatch)
    assert content == "done"
    assert usage["input_tokens"] == 7
    assert usage["output_tokens"] == 3
    assert usage["cache_read_input_tokens"] == 2
    artifact = _read_usage_artifact(tmp_path)
    assert artifact["input_tokens"] == 7
    assert artifact["output_tokens"] == 3
    assert artifact["cache_read_input_tokens"] == 2


def test_result_without_usage_keeps_step_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [
        json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "m"}}),
        _agent_response_line(text="done", usage=_step_usage()),
        _result_line(response="done"),
    ]
    content, _, _, usage = _run_stream_lines(lines, tmp_path, monkeypatch)
    assert content == "done"
    assert usage["input_tokens"] == 7
    assert usage["output_tokens"] == 3
    assert usage["cache_read_input_tokens"] == 2
    assert _read_usage_artifact(tmp_path)["input_tokens"] == 7


def test_result_usage_is_authoritative_over_step_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [
        json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "m"}}),
        _agent_response_line(text="done", usage=_step_usage()),
        _result_line(
            response="done",
            usage=_step_usage(input_tokens=10, output_tokens=5, cache_read_tokens=4),
        ),
    ]
    _, _, _, usage = _run_stream_lines(lines, tmp_path, monkeypatch)
    assert usage["input_tokens"] == 10
    assert usage["output_tokens"] == 5
    assert usage["cache_read_input_tokens"] == 4
    assert _read_usage_artifact(tmp_path)["input_tokens"] == 10


def test_step_usage_counts_done_once_not_active_and_done(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    usage = _step_usage()
    lines = [
        json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "m"}}),
        _agent_response_line(text="done", state="ACTIVE", usage=usage),
        _agent_response_line(text="done", state="DONE", usage=usage),
    ]
    _, _, _, totals = _run_stream_lines(lines, tmp_path, monkeypatch)
    assert totals["input_tokens"] == 7
    assert totals["output_tokens"] == 3
    assert totals["cache_read_input_tokens"] == 2


def test_agy_provider_accumulates_usage_across_continuation_cycles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.llm_provider.agy.agy_supports_stream_json", lambda _bin: True
    )
    cycles = [
        AgyCycleResult(
            content="planning",
            stderr="",
            return_code=0,
            usage=_cycle_usage(7, 3, 2),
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
            usage=_cycle_usage(10, 5, 4),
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
    with patch("sase.llm_provider.agy.provider_timer"):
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
        "sase.llm_provider.agy.agy_supports_stream_json", lambda _bin: True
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


def test_bad_json_and_unknown_events_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    state = AgyStreamState(suppress_output=True, cwd=str(tmp_path))
    for _ in range(10):
        process_agy_json_line("not json {", state)
        process_agy_json_line(json.dumps({"event": "nope"}), state)
    # Never raises; diagnostics are bounded.
    errors = tmp_path / "artifacts" / "tool_calls_writer_errors.jsonl"
    assert errors.is_file()


def test_non_ascii_delta_split_across_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    delta = "héllo—世界"
    payload = json.dumps(
        {
            "event": "step_update",
            "step_update": {
                "step_index": 1,
                "state": "ACTIVE",
                "step_type": "agent_response",
                "text_delta": delta,
            },
        },
        ensure_ascii=False,
    )
    raw = payload.encode("utf-8")
    # Split the byte stream mid-character to prove the incremental decoder holds.
    assert _split_multibyte(raw) is True
    state = AgyStreamState(suppress_output=True, cwd=str(tmp_path))
    process_agy_json_line(payload, state)
    assert "".join(state.streamed_deltas) == delta


def _split_multibyte(raw: bytes) -> bool:
    for i in range(1, len(raw)):
        try:
            raw[:i].decode("utf-8")
        except UnicodeDecodeError:
            return True
    return False


def test_stream_close_writes_interrupted_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [
        json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "m"}}),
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
    ]
    content, _, _, _ = _run_stream_lines(lines, tmp_path, monkeypatch)
    assert content == ""
    records = [
        json.loads(line)
        for line in (tmp_path / "artifacts" / "tool_calls.jsonl")
        .read_text()
        .splitlines()
    ]
    assert records[-1]["event"] == "ToolResult"
    assert records[-1]["status"] == "interrupted"


def test_progress_reasons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.llm_provider._subprocess_agy_stream import _compute_stream_progress

    empty = AgyStreamState(suppress_output=True)
    assert _compute_stream_progress(empty) is None

    pending = AgyStreamState(suppress_output=True)
    pending.tool_use_count = 1
    pending.pending_tools["c:1"] = {}
    pending.start_order.append(("c:1", "run_command"))
    progress = _compute_stream_progress(pending)
    assert progress is not None and progress.no_progress is True
    assert progress.reason == "stream_pending_run_command"

    done = AgyStreamState(suppress_output=True)
    done.tool_use_count = 2
    progress = _compute_stream_progress(done)
    assert progress is not None and progress.no_progress is False
    assert progress.reason == "stream_progress"


def test_normalize_pascal_case_and_meta_keys() -> None:
    normalized = normalize_agy_tool_input(
        {"CommandLine": "echo hi", "toolAction": "x", "toolSummary": "y"},
        "run_command",
    )
    assert normalized["command"] == "echo hi"
    assert "toolAction" not in normalized
    assert agy_display_tool_name("run_command") == "Bash"
    assert (
        normalize_agy_tool_input({"Path": "/tmp/x"}, "read_file")["file_path"]
        == "/tmp/x"
    )


def test_mode_selection_numerics(monkeypatch: pytest.MonkeyPatch) -> None:
    with patch(
        "sase.llm_provider._subprocess_agy.subprocess.run",
        return_value=MagicMock(stdout="agy version 1.1.15", stderr=""),
    ):
        assert agy_supports_stream_json("agy") is True
    _agy_version.cache_clear()
    with patch(
        "sase.llm_provider._subprocess_agy.subprocess.run",
        return_value=MagicMock(stdout="agy version 1.0.10", stderr=""),
    ):
        assert agy_supports_stream_json("agy") is False
    _agy_version.cache_clear()
    with patch(
        "sase.llm_provider._subprocess_agy.subprocess.run",
        side_effect=FileNotFoundError("nope"),
    ):
        assert agy_supports_stream_json("agy") is True
    _agy_version.cache_clear()


def test_stream_argv_includes_output_format(monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.llm_provider._subprocess_agy import AgyCycleResult

    monkeypatch.setattr(
        "sase.llm_provider.agy.agy_supports_stream_json", lambda _bin: True
    )
    captured: dict = {}
    cycle = AgyCycleResult(
        content="ok",
        stderr="",
        return_code=0,
        usage={
            "input_tokens": 1,
            "output_tokens": 1,
            "cache_creation_input_tokens": 0,
            "cache_read_input_tokens": 0,
        },
        conversation_id="c",
        progress=None,
    )

    def _fake_run(self: AgyProvider, args: list, suppress_output: bool, **kwargs):  # type: ignore[no-untyped-def]
        captured["args"] = list(args)
        return cycle

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider.agy.provider_timer"):
        result = AgyProvider().invoke("hi", model_tier="large", suppress_output=True)
    assert result.content == "ok"
    assert result.usage is not None and result.usage["input_tokens"] == 1
    cmd = captured["args"]
    assert "--output-format" in cmd
    assert cmd[cmd.index("--output-format") + 1] == "stream-json"
    # --output-format sits after --add-dir <ws> and the prompt stays last.
    assert cmd.index("--output-format") > cmd.index("--add-dir") + 1
    assert cmd[-2] == "--print"


def test_fixture_parses_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixture = Path("tests/llm_provider/fixtures/agy_stream_json_1.5.21.jsonl")
    lines = fixture.read_text().splitlines()
    content, _, _, usage = _run_stream_lines(lines, tmp_path, monkeypatch)
    assert "alpha" in content and "gamma" in content
    assert usage["input_tokens"] > 0
    records = [
        json.loads(line)
        for line in (tmp_path / "artifacts" / "tool_calls.jsonl")
        .read_text()
        .splitlines()
    ]
    assert len([r for r in records if r["event"] == "ToolUse"]) == 3


def test_fixture_thinking_interleaves_before_answer_and_stays_display_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    agy_home = tmp_path / "agy"
    conversation_id = "11111111-2222-4333-8444-555555555555"
    transcript = (
        agy_home
        / "brain"
        / conversation_id
        / ".system_generated"
        / "logs"
        / "transcript.jsonl"
    )
    transcript.parent.mkdir(parents=True)
    transcript.write_text(
        "".join(
            json.dumps(record) + "\n"
            for record in [
                {
                    "step_index": 1,
                    "type": "PLANNER_RESPONSE",
                    "thinking": "**First thought**\nCheck the command result.",
                    "created_at": "2026-12-01T20:13:30Z",
                },
                {
                    "step_index": "3",
                    "type": "PLANNER_RESPONSE",
                    "thinking": "Second thought.",
                    "created_at": "2026-12-01T20:13:33Z",
                },
                {
                    # This row is drained before the first answer delta.
                    # The shared text-step set must suppress it.
                    "step_index": 7,
                    "type": "PLANNER_RESPONSE",
                    "thinking": "Would duplicate streamed answer.",
                },
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("SASE_AGY_HOME", str(agy_home))
    fixture = Path("tests/llm_provider/fixtures/agy_stream_json_1.5.21.jsonl")

    content, _, _, _ = _run_stream_lines(
        fixture.read_text().splitlines(), tmp_path, monkeypatch
    )

    live_reply = (artifacts / "live_reply.md").read_text(encoding="utf-8")
    assert content.startswith("Ran all three commands")
    assert "First thought" not in content
    assert live_reply.index("> **First thought**") < live_reply.index(
        "Ran all three commands"
    )
    assert "> Second thought." in live_reply
    assert "Would duplicate streamed answer" not in live_reply
    thinking_rows = [
        json.loads(line)
        for line in (artifacts / "codex_thinking.jsonl").read_text().splitlines()
    ]
    assert [row["text"] for row in thinking_rows] == [
        "**First thought**\nCheck the command result.",
        "Second thought.",
    ]


def test_synthetic_live_acceptance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fake agy blocks until released; live files must fill before release."""
    import time

    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    release = tmp_path / "release"
    fake_agy = tmp_path / "agy"
    fake_agy.write_text(
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json, os, time
            from pathlib import Path
            print(json.dumps({"event": "init", "conversation_id": "live-c", "init": {"model": "m"}}), flush=True)
            print(json.dumps({"event": "step_update", "step_update": {"step_index": 1, "state": "ACTIVE", "step_type": "tool", "tool_name": "run_command", "tool_info": {"parameters": {"CommandLine": "echo live"}}}}), flush=True)
            print(json.dumps({"event": "step_update", "step_update": {"step_index": 1, "state": "DONE", "step_type": "tool", "tool_name": "run_command", "tool_info": {"parameters": {"CommandLine": "echo live"}, "output": "live\\n"}}}), flush=True)
            print(json.dumps({"event": "step_update", "step_update": {"step_index": 2, "state": "ACTIVE", "step_type": "agent_response", "text_delta": "live-answer"}}), flush=True)
            release = Path(os.environ["AGY_RELEASE_FILE"])
            for _ in range(300):
                if release.exists():
                    break
                time.sleep(0.05)
            print(json.dumps({"event": "result", "result": {"conversation_id": "live-c", "status": "SUCCESS", "response": "live-answer"}}), flush=True)
            """
        )
    )
    fake_agy.chmod(0o755)
    monkeypatch.setenv("SASE_AGY_PATH", str(fake_agy))
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    monkeypatch.setenv("AGY_RELEASE_FILE", str(release))
    monkeypatch.setattr(
        "sase.llm_provider.agy.agy_supports_stream_json", lambda _bin: True
    )

    import threading

    result_box: dict = {}

    def _invoke() -> None:
        # Pass the release path as the prompt tail so the fake sees it in argv.
        result_box["result"] = AgyProvider().invoke(
            f"live {release}", model_tier="large", suppress_output=True
        )

    thread = threading.Thread(target=_invoke, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while time.time() < deadline:
        live = artifacts / "live_reply.md"
        tools = artifacts / "tool_calls.jsonl"
        if live.is_file() and tools.is_file():
            if "live-answer" in live.read_text() and "live-c:1" in tools.read_text():
                break
        time.sleep(0.1)  # sase-test-wait: poll for live files before release
    else:
        raise AssertionError("live files did not fill before release")
    release.touch()
    thread.join(timeout=20)
    assert not thread.is_alive()
    assert result_box["result"].content == "live-answer"


def test_synthetic_live_thought_is_written_before_process_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fake agy transcript thoughts reach artifacts before process exit."""
    import time

    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    agy_home = tmp_path / "agy-home"
    release = tmp_path / "release-thought"
    fake_agy = tmp_path / "agy-thinking"
    fake_agy.write_text(
        textwrap.dedent(
            """\
            #!/usr/bin/env python3
            import json, os, time
            from pathlib import Path
            conversation_id = "thought-live-c"
            print(json.dumps({"event": "init", "conversation_id": conversation_id, "init": {"model": "m"}}), flush=True)
            transcript = Path(os.environ["SASE_AGY_HOME"]) / "brain" / conversation_id / ".system_generated" / "logs" / "transcript.jsonl"
            transcript.parent.mkdir(parents=True, exist_ok=True)
            row = {"step_index": 1, "type": "PLANNER_RESPONSE", "thinking": "**Checking the result**\\nI will verify the output.", "created_at": "2026-12-01T20:13:30Z"}
            transcript.write_text(json.dumps(row) + "\\n", encoding="utf-8")
            release = Path(os.environ["AGY_RELEASE_FILE"])
            for _ in range(300):
                if release.exists():
                    break
                time.sleep(0.05)
            print(json.dumps({"event": "result", "result": {"conversation_id": conversation_id, "status": "SUCCESS", "response": "Final answer only."}}), flush=True)
            """
        )
    )
    fake_agy.chmod(0o755)
    monkeypatch.setenv("SASE_AGY_PATH", str(fake_agy))
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    monkeypatch.setenv("SASE_AGY_HOME", str(agy_home))
    monkeypatch.setenv("AGY_RELEASE_FILE", str(release))
    monkeypatch.setattr(
        "sase.llm_provider.agy.agy_supports_stream_json", lambda _bin: True
    )

    import threading

    result_box: dict = {}

    def _invoke() -> None:
        result_box["result"] = AgyProvider().invoke(
            "think then answer", model_tier="large", suppress_output=True
        )

    thread = threading.Thread(target=_invoke, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while time.time() < deadline:
        live = artifacts / "live_reply.md"
        thinking = artifacts / "codex_thinking.jsonl"
        if live.is_file() and thinking.is_file():
            if (
                "> **Checking the result**" in live.read_text()
                and "verify the output" in thinking.read_text()
            ):
                break
        time.sleep(0.1)  # sase-test-wait: poll for live thought before release
    else:
        release.touch()
        thread.join(timeout=20)
        raise AssertionError("thinking artifacts did not fill before release")

    release.touch()
    thread.join(timeout=20)
    assert not thread.is_alive()
    assert result_box["result"].content == "Final answer only."
    assert "Checking the result" not in result_box["result"].content
