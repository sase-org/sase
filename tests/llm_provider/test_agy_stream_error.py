"""Agy stream-error and unknown-state handling tests."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.llm_provider._subprocess_agy import _agy_version
from sase.llm_provider._subprocess_agy_stream_events import process_agy_json_line
from sase.llm_provider._subprocess_agy_stream_state import AgyStreamState
from sase.llm_provider.agy import AgyProvider

from ._agy_completion_guard_helpers import run_parser_lines, tool_records


@pytest.fixture(autouse=True)
def _clear_agy_version_cache():
    _agy_version.cache_clear()
    yield
    _agy_version.cache_clear()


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
        parsed = run_parser_lines(lines, tmp_path)
        assert parsed.progress is not None and not parsed.progress.no_progress
        return parsed

    monkeypatch.setattr(AgyProvider, "_run_subprocess", _fake_run)
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
        result = AgyProvider().invoke("hi", model_tier="large", suppress_output=True)

    assert calls["n"] == 1
    assert result.content == "Recovered answer."
    records = tool_records(tmp_path)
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
