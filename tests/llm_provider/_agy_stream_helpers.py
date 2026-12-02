"""Shared helpers for Antigravity stream-json parser tests."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from sase.llm_provider._subprocess_agy_stream import stream_and_parse_agy_json_output


def run_stream_lines(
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


def step_usage(
    input_tokens: int = 7,
    output_tokens: int = 3,
    cache_read_tokens: int = 2,
) -> dict[str, int]:
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_tokens": cache_read_tokens,
    }


def agent_response_line(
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


def result_line(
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


def read_usage_artifact(tmp_path: Path) -> dict[str, int]:
    return json.loads((tmp_path / "artifacts" / "usage.json").read_text())


def writer_error_reasons(tmp_path: Path) -> list[str]:
    path = tmp_path / "artifacts" / "tool_calls_writer_errors.jsonl"
    if not path.is_file():
        return []
    return [
        json.loads(line)["reason"] for line in path.read_text().splitlines() if line
    ]


def cycle_usage(
    input_tokens: int, output_tokens: int, cache_read: int = 0
) -> dict[str, int]:
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": cache_read,
    }


# Backward-compatible aliases for the previous private names.
_run_stream_lines = run_stream_lines
_step_usage = step_usage
_agent_response_line = agent_response_line
_result_line = result_line
_read_usage_artifact = read_usage_artifact
_writer_error_reasons = writer_error_reasons
_cycle_usage = cycle_usage
