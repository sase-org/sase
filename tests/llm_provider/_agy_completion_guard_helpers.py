"""Shared helpers for Agy completion guard and stream-error tests."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from sase.llm_provider._subprocess_agy import AgyCycleResult, AgyTurnProgress
from sase.llm_provider._subprocess_agy_stream import stream_and_parse_agy_json_output


def cycle_usage(input_tokens: int = 7, output_tokens: int = 3) -> dict[str, int]:
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 2,
    }


def pending_progress(tool_use_count: int = 2) -> AgyTurnProgress:
    return AgyTurnProgress(
        no_progress=True,
        reason="stream_pending_run_command",
        tool_use_count=tool_use_count,
    )


def success_progress(tool_use_count: int = 1) -> AgyTurnProgress:
    return AgyTurnProgress(
        no_progress=False, reason="stream_progress", tool_use_count=tool_use_count
    )


def guard_entries(tmp_path: Path) -> list[dict]:
    path = tmp_path / "wait_guard_log.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def tool_records(tmp_path: Path) -> list[dict]:
    path = tmp_path / "tool_calls.jsonl"
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def run_parser_lines(lines: list[str], cwd: Path) -> AgyCycleResult:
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


def incident_lines(distinctive: str) -> list[str]:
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
