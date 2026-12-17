"""Provider wiring, fixtures, and live acceptance for agy stream-json."""

from __future__ import annotations

import json
import textwrap
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sase.llm_provider._subprocess_agy import (
    _agy_version,
    agy_supports_stream_json,
)
from sase.llm_provider._subprocess_agy_stream_state import AgyStreamState
from sase.llm_provider._tool_call_agy import (
    agy_display_tool_name,
    normalize_agy_tool_input,
)
from sase.llm_provider.agy import AgyProvider

from ._agy_stream_helpers import run_stream_lines


@pytest.fixture(autouse=True)
def _clear_agy_version_cache():
    _agy_version.cache_clear()
    yield
    _agy_version.cache_clear()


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
        "sase.llm_provider._agy_invocation.agy_supports_stream_json", lambda _bin: True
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
    with patch("sase.llm_provider._agy_invocation.provider_timer"):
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
    content, _, _, usage = run_stream_lines(lines, tmp_path, monkeypatch)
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

    content, _, _, _ = run_stream_lines(
        fixture.read_text().splitlines(), tmp_path, monkeypatch
    )

    live_reply = (artifacts / "live_reply.md").read_text(encoding="utf-8")
    assert content.startswith("Ran all three commands")
    assert "First thought" not in content
    assert live_reply.index(
        "**First thought**\nCheck the command result."
    ) < live_reply.index("Ran all three commands")
    assert "Second thought." in live_reply
    assert "> **First thought**" not in live_reply
    assert "> Second thought." not in live_reply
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
        "sase.llm_provider._agy_invocation.agy_supports_stream_json", lambda _bin: True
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
        "sase.llm_provider._agy_invocation.agy_supports_stream_json", lambda _bin: True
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
            live_text = live.read_text()
            if (
                "**Checking the result**" in live_text
                and "verify the output" in thinking.read_text()
            ):
                assert "> **Checking the result**" not in live_text
                break
        time.sleep(0.1)  # sase-test-wait: poll for live thought before release
    else:
        release.touch()
        thread.join(timeout=20)
        raise AssertionError("thinking artifacts did not fill before release")

    release.touch()
    thread.join(timeout=20)
    assert not thread.is_alive()
    assert "> **Checking the result**" not in (artifacts / "live_reply.md").read_text()
    assert result_box["result"].content == "Final answer only."
    assert "Checking the result" not in result_box["result"].content


def test_gemini_thinking_chunks_write_unprefixed_live_reply_and_timestamps(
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
    raw_thoughts = [
        "**Inspecting the workspace**\nCheck the current state.\n\n",
        "  First paragraph.\n\nSecond paragraph.\n\n",
        "Note:\n> quoted\n\n",
    ]
    transcript.write_text(
        "".join(
            json.dumps(
                {
                    "step_index": step_index,
                    "type": "PLANNER_RESPONSE",
                    "thinking": thinking,
                    "created_at": f"2026-12-01T20:13:3{step_index}Z",
                }
            )
            + "\n"
            for step_index, thinking in zip((1, 3, 5), raw_thoughts, strict=True)
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("SASE_AGY_HOME", str(agy_home))
    fixture = Path("tests/llm_provider/fixtures/agy_stream_json_1.5.21.jsonl")

    run_stream_lines(fixture.read_text().splitlines(), tmp_path, monkeypatch)

    expected_chunks = [
        "**Inspecting the workspace**\nCheck the current state.",
        "First paragraph.\n\nSecond paragraph.",
        "Note:\n> quoted",
    ]
    live_bytes = (artifacts / "live_reply.md").read_bytes()
    live_reply = live_bytes.decode("utf-8")
    expected_prefix = "\n\n".join(expected_chunks) + "\n\n"
    assert live_reply.startswith(expected_prefix)
    assert live_reply[len(expected_prefix) :].startswith("Ran all three commands")
    assert all(line != ">" for line in live_reply.splitlines())
    assert "> **Inspecting the workspace**" not in live_reply
    assert "> First paragraph." not in live_reply
    assert "> Note:" not in live_reply
    assert "\nNote:\n> quoted\n\n" in live_reply

    timestamps = [
        json.loads(line)
        for line in (artifacts / "live_reply_timestamps.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
        if line
    ]
    assert len(timestamps) == 4
    offsets = [int(entry["byte_offset"]) for entry in timestamps]
    assert live_bytes[offsets[0] : offsets[1]].decode("utf-8") == expected_chunks[0]
    assert (
        live_bytes[offsets[1] : offsets[2]].decode("utf-8")
        == "\n\n" + expected_chunks[1]
    )
    assert (
        live_bytes[offsets[2] : offsets[3]].decode("utf-8")
        == "\n\n" + expected_chunks[2]
    )
    assert (
        live_bytes[offsets[3] :]
        .decode("utf-8")
        .startswith("\n\nRan all three commands")
    )

    thinking_rows = [
        json.loads(line)
        for line in (artifacts / "codex_thinking.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
    ]
    assert [row["text"] for row in thinking_rows] == raw_thoughts
