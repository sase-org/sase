"""Tests for Antigravity's fail-soft display-only thinking transcript tail."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.llm_provider._agy_thinking_tail import (
    AGY_THINKING_TAIL_UNAVAILABLE,
    AgyThinkingTail,
    truncate_agy_thinking,
)

_CONVERSATION_ID = "11111111-2222-4333-8444-555555555555"


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _transcript_path(home: Path, conversation_id: str = _CONVERSATION_ID) -> Path:
    path = (
        home
        / "brain"
        / conversation_id
        / ".system_generated"
        / "logs"
        / "transcript.jsonl"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _record(
    step_index: int | str,
    thinking: str,
    *,
    created_at: str = "2026-12-01T20:13:30Z",
    content: str | None = None,
) -> str:
    record: dict[str, object] = {
        "step_index": step_index,
        "type": "PLANNER_RESPONSE",
        "thinking": thinking,
        "created_at": created_at,
    }
    if content is not None:
        record["content"] = content
    return json.dumps(record) + "\n"


def _diagnostics(artifacts: Path) -> list[dict[str, object]]:
    path = artifacts / "tool_calls_writer_errors.jsonl"
    if not path.is_file():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_tail_reads_incremental_line_and_deduplicates_int_and_string_steps(
    tmp_path: Path,
) -> None:
    home = tmp_path / "agy"
    path = _transcript_path(home)
    complete = _record(1, "First thought.")
    split_at = len(complete) // 2
    path.write_text(complete[:split_at], encoding="utf-8")
    clock = _Clock()
    thoughts: list[tuple[str, str]] = []
    tail = AgyThinkingTail(
        _CONVERSATION_ID,
        lambda text, timestamp: thoughts.append((text, timestamp)),
        agy_home=home,
        clock=clock,
    )

    tail.tick()
    assert thoughts == []
    with path.open("a", encoding="utf-8") as handle:
        handle.write(complete[split_at:])
        handle.write(_record("1", "Duplicate thought."))
    clock.advance(0.3)
    tail.tick()

    assert thoughts == [("First thought.", "2026-12-01T20:13:30Z")]
    tail.finish()


def test_tail_skips_content_and_streamed_text_steps(tmp_path: Path) -> None:
    home = tmp_path / "agy"
    _transcript_path(home).write_text(
        "".join(
            [
                _record(1, "Has final content.", content="answer"),
                _record(2, "Has streamed text."),
                _record(3, "Should be shown."),
            ]
        ),
        encoding="utf-8",
    )
    thoughts: list[str] = []
    text_steps = {"2"}
    tail = AgyThinkingTail(
        _CONVERSATION_ID,
        lambda text, _timestamp: thoughts.append(text),
        agy_home=home,
        text_steps=text_steps,
    )

    tail.drain()

    assert thoughts == ["Should be shown."]


def test_tail_prefilters_non_candidates_and_skips_oversize_lines(
    tmp_path: Path,
) -> None:
    home = tmp_path / "agy"
    path = _transcript_path(home)
    good = _record(3, "Behind an oversize row.")
    path.write_bytes(
        b"{"
        + b"x" * (4 * 1024 * 1024 + 20)
        + b"}\n"
        + b'{"type":"GENERIC","thinking":"skip"}\n'
        + b'{"type":"PLANNER_RESPONSE","content":"no thinking"}\n'
        + good.encode("utf-8")
    )
    thoughts: list[str] = []
    tail = AgyThinkingTail(
        _CONVERSATION_ID,
        lambda text, _timestamp: thoughts.append(text),
        agy_home=home,
    )

    tail.drain()

    assert thoughts == ["Behind an oversize row."]


def test_tail_finds_transcript_that_appears_after_ticks(tmp_path: Path) -> None:
    home = tmp_path / "agy"
    clock = _Clock()
    thoughts: list[str] = []
    tail = AgyThinkingTail(
        _CONVERSATION_ID,
        lambda text, _timestamp: thoughts.append(text),
        agy_home=home,
        clock=clock,
    )

    tail.tick()
    clock.advance(0.3)
    tail.tick()
    assert thoughts == []

    _transcript_path(home).write_text(_record("4", "Found later."), encoding="utf-8")
    clock.advance(1.0)
    tail.tick()

    assert thoughts == ["Found later."]


def test_missing_transcript_records_one_diagnostic_on_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    thoughts: list[str] = []
    tail = AgyThinkingTail(
        _CONVERSATION_ID,
        lambda text, _timestamp: thoughts.append(text),
        agy_home=tmp_path / "missing",
        clock=_Clock(),
    )

    tail.tick()
    tail.finish()
    tail.finish()

    assert thoughts == []
    diagnostics = [
        item
        for item in _diagnostics(artifacts)
        if item["reason"] == AGY_THINKING_TAIL_UNAVAILABLE
    ]
    assert len(diagnostics) == 1
    assert diagnostics[0]["cause"] == "transcript_not_found"
    assert diagnostics[0]["conversation_id"] == _CONVERSATION_ID


def test_malformed_record_disables_tail_with_one_diagnostic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    path = _transcript_path(tmp_path / "agy")
    path.write_text(
        '{"type":"PLANNER_RESPONSE","thinking":oops}\n'
        + _record(2, "Must not be reached."),
        encoding="utf-8",
    )
    thoughts: list[str] = []
    tail = AgyThinkingTail(
        _CONVERSATION_ID,
        lambda text, _timestamp: thoughts.append(text),
        agy_home=tmp_path / "agy",
    )

    tail.drain()
    tail.tick()
    tail.finish()

    assert thoughts == []
    diagnostics = _diagnostics(artifacts)
    assert len(diagnostics) == 1
    assert diagnostics[0]["reason"] == AGY_THINKING_TAIL_UNAVAILABLE
    assert diagnostics[0]["cause"] == "malformed_record"


def test_read_error_is_fail_soft_and_public_methods_remain_safe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    path = _transcript_path(tmp_path / "agy")
    path.write_text(_record(1, "Never reached."), encoding="utf-8")
    original_open = Path.open

    def failing_open(target: Path, *args: object, **kwargs: object):
        if target == path:
            raise OSError("unreadable transcript")
        return original_open(target, *args, **kwargs)

    monkeypatch.setattr(Path, "open", failing_open)
    tail = AgyThinkingTail(
        _CONVERSATION_ID,
        lambda _text, _timestamp: None,
        agy_home=tmp_path / "agy",
        clock=_Clock(),
    )

    tail.tick()
    tail.drain()
    tail.finish()

    diagnostics = _diagnostics(artifacts)
    assert len(diagnostics) == 1
    assert diagnostics[0]["cause"] == "read_error"


def test_display_truncation_prefers_paragraph_then_sentence_boundaries() -> None:
    paragraph_text = "A paragraph.\n\n" + "B" * 20
    sentence_text = "A complete sentence. " + "B" * 20

    assert truncate_agy_thinking(paragraph_text, 15) == "A paragraph.…"
    assert truncate_agy_thinking(sentence_text, 25) == "A complete sentence.…"
    assert truncate_agy_thinking("Short.", 15) == "Short."


def test_display_truncation_strips_surrounding_whitespace_without_dropping_paragraphs() -> (
    None
):
    assert truncate_agy_thinking("Short.\n\n") == "Short."
    assert truncate_agy_thinking("  Para 1.\n\nPara 2.\n\n") == "Para 1.\n\nPara 2."
    assert truncate_agy_thinking("A" * 15 + "\n\n", 15) == "A" * 15
    assert truncate_agy_thinking("  \n\n\t ") == ""
