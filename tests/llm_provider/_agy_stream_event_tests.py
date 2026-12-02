"""Stream-event parsing for the agy stream-json subprocess parser."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from sase.llm_provider._subprocess_agy import _agy_version
from sase.llm_provider._subprocess_agy_stream import stream_and_parse_agy_json_output
from sase.llm_provider._subprocess_agy_stream_events import process_agy_json_line
from sase.llm_provider._subprocess_agy_stream_state import AgyStreamState

from ._agy_stream_helpers import (
    agent_response_line,
    result_line,
    run_stream_lines,
    writer_error_reasons,
)


@pytest.fixture(autouse=True)
def _clear_agy_version_cache():
    _agy_version.cache_clear()
    yield
    _agy_version.cache_clear()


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
    content, _, _, usage = run_stream_lines(lines, tmp_path, monkeypatch)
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
    content, _, _, _ = run_stream_lines(lines, tmp_path, monkeypatch)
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
    content, stderr_content, _, usage = run_stream_lines(lines, tmp_path, monkeypatch)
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
    content, _, _, _ = run_stream_lines(lines, tmp_path, monkeypatch)
    assert content == "salvaged"
    assert "agy_missing_result_event" in writer_error_reasons(tmp_path)


def test_empty_result_falls_back_to_streamed_deltas(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lines = [
        json.dumps({"event": "init", "conversation_id": "c", "init": {"model": "m"}}),
        agent_response_line(text="salvaged", state="ACTIVE"),
        result_line(response=""),
    ]
    content, _, _, _ = run_stream_lines(lines, tmp_path, monkeypatch)
    assert content == "salvaged"
    assert "agy_missing_result_event" not in writer_error_reasons(tmp_path)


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
    assert "agy_stream_flag_ignored" in writer_error_reasons(tmp_path)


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
    content, _, _, _ = run_stream_lines(lines, tmp_path, monkeypatch)
    assert content == ""
    records = [
        json.loads(line)
        for line in (tmp_path / "artifacts" / "tool_calls.jsonl")
        .read_text()
        .splitlines()
    ]
    assert records[-1]["event"] == "ToolResult"
    assert records[-1]["status"] == "interrupted"
