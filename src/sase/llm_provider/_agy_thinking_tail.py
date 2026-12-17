"""Fail-soft display-only tail of an Antigravity conversation transcript.

Antigravity's stream-json output omits planner thinking summaries, while its
private ``brain/<conversation>/.system_generated/logs/transcript.jsonl`` log
records them after each planner step. This tail polls that append-only JSONL
file and forwards eligible summaries to a callback. Callers must keep those
summaries out of returned assistant content.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Callable, MutableSet
from pathlib import Path
from typing import Any, BinaryIO

from ._subprocess_agy import agy_home_dir
from ._tool_call_io import append_tool_call_collector_diagnostic

# --- Transcript vocabulary -------------------------------------------------

AGY_THINKING_TAIL_UNAVAILABLE = "agy_thinking_tail_unavailable"

_TRANSCRIPT_TYPE = "PLANNER_RESPONSE"
_TYPE_FIELD = "type"
_THINKING_FIELD = "thinking"
_CONTENT_FIELD = "content"
_STEP_INDEX_FIELD = "step_index"
_CREATED_AT_FIELD = "created_at"

_CAUSE_TRANSCRIPT_NOT_FOUND = "transcript_not_found"
_CAUSE_READ_ERROR = "read_error"
_CAUSE_MALFORMED_RECORD = "malformed_record"
_CAUSE_UNEXPECTED_ERROR = "unexpected_error"

_PREFILTER_PLANNER_RESPONSE = b"PLANNER_RESPONSE"
_PREFILTER_THINKING = b"thinking"

_TICK_INTERVAL_SECONDS = 0.25
_LOCATE_INTERVAL_SECONDS = 1.0
_MAX_READ_BYTES = 1024 * 1024
_MAX_LINE_BYTES = 4 * 1024 * 1024
_DISPLAY_THOUGHT_CAP = 900


class AgyThinkingTail:
    """Poll one agy transcript for display-only planner thinking summaries.

    ``on_thought`` receives the complete thinking string and its timestamp.
    ``text_steps`` is the stream parser's live set of assistant-response step
    indexes; sharing that set prevents a transcript row from duplicating a
    step that also produced visible answer text.
    """

    def __init__(
        self,
        conversation_id: str,
        on_thought: Callable[[str, str], None],
        *,
        agy_home: Path | str | None = None,
        clock: Callable[[], float] | None = None,
        text_steps: MutableSet[str] | None = None,
    ) -> None:
        self._conversation_id = conversation_id
        self._on_thought = on_thought
        self._agy_home = Path(agy_home).expanduser() if agy_home is not None else None
        self._clock = clock if clock is not None else time.monotonic
        self._text_steps = text_steps if text_steps is not None else set()
        self._handle: BinaryIO | None = None
        self._buffer = b""
        self._skip_to_newline = False
        self._seen_steps: set[str] = set()
        self._disabled = False
        self._diagnostic_recorded = False
        self._last_tick: float | None = None
        self._last_locate: float | None = None

    def tick(self) -> None:
        """Rate-limited poll for newly appended transcript bytes. Never raises."""

        def _tick() -> None:
            now = self._clock()
            if (
                self._last_tick is not None
                and now - self._last_tick < _TICK_INTERVAL_SECONDS
            ):
                return
            self._last_tick = now
            self._poll(to_eof=False)

        self._guarded(_tick)

    def drain(self) -> None:
        """Read available bytes with rate-limited lookup. Never raises."""

        self._guarded(lambda: self._poll(to_eof=True))

    def finish(self) -> None:
        """Do a final drain, report a missing transcript once, and close. Never raises."""

        def _finish() -> None:
            if not self._disabled:
                self._poll(to_eof=True)
                if self._handle is None:
                    self._record_diagnostic(_CAUSE_TRANSCRIPT_NOT_FOUND)
            self._close_handle()
            self._disabled = True

        self._guarded(_finish)
        self._close_handle()
        self._disabled = True

    def _guarded(self, fn: Callable[[], None]) -> None:
        if self._disabled:
            return
        try:
            fn()
        except OSError as exc:
            self._disable(_CAUSE_READ_ERROR, error=str(exc))
        except Exception as exc:
            self._disable(_CAUSE_UNEXPECTED_ERROR, error=str(exc))

    def _poll(self, *, to_eof: bool) -> None:
        self._ensure_handle()
        if self._handle is not None:
            self._read_new_bytes(to_eof=to_eof)

    def _ensure_handle(self) -> None:
        if self._handle is not None:
            return
        now = self._clock()
        if (
            self._last_locate is not None
            and now - self._last_locate < _LOCATE_INTERVAL_SECONDS
        ):
            return
        self._last_locate = now
        home = self._agy_home if self._agy_home is not None else agy_home_dir()
        path = (
            home
            / "brain"
            / self._conversation_id
            / ".system_generated"
            / "logs"
            / "transcript.jsonl"
        )
        if not path.is_file():
            return
        self._handle = path.open("rb", buffering=0)

    def _read_new_bytes(self, *, to_eof: bool) -> None:
        handle = self._handle
        if handle is None:
            return
        remaining: int | None = None if to_eof else _MAX_READ_BYTES
        while remaining is None or remaining > 0:
            size = (
                _MAX_READ_BYTES
                if remaining is None
                else min(_MAX_READ_BYTES, remaining)
            )
            chunk = handle.read(size)
            if not chunk:
                return
            if remaining is not None:
                remaining -= len(chunk)
            self._feed(chunk)
            if self._disabled:
                return

    def _feed(self, data: bytes) -> None:
        if self._skip_to_newline:
            newline_at = data.find(b"\n")
            if newline_at < 0:
                return
            data = data[newline_at + 1 :]
            self._skip_to_newline = False
            self._buffer = b""
        self._buffer += data
        while True:
            newline_at = self._buffer.find(b"\n")
            if newline_at < 0:
                if len(self._buffer) > _MAX_LINE_BYTES:
                    self._buffer = b""
                    self._skip_to_newline = True
                return
            line = self._buffer[:newline_at]
            self._buffer = self._buffer[newline_at + 1 :]
            if len(line) <= _MAX_LINE_BYTES:
                self._consider_line(line)
                if self._disabled:
                    return

    def _consider_line(self, line: bytes) -> None:
        if (
            not line
            or _PREFILTER_PLANNER_RESPONSE not in line
            or _PREFILTER_THINKING not in line
        ):
            return
        try:
            record = json.loads(line)
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._disable(_CAUSE_MALFORMED_RECORD)
            return
        if not isinstance(record, dict):
            self._disable(_CAUSE_MALFORMED_RECORD)
            return
        self._maybe_emit(record)

    def _maybe_emit(self, record: dict[str, Any]) -> None:
        if record.get(_TYPE_FIELD) != _TRANSCRIPT_TYPE:
            return
        thinking = record.get(_THINKING_FIELD)
        if not isinstance(thinking, str) or not thinking.strip():
            return
        content = record.get(_CONTENT_FIELD)
        if content is not None and content != "":
            return
        raw_step_index = record.get(_STEP_INDEX_FIELD)
        if isinstance(raw_step_index, bool):
            return
        if isinstance(raw_step_index, int):
            step_index = str(raw_step_index)
        elif isinstance(raw_step_index, str) and raw_step_index.isdigit():
            step_index = raw_step_index
        else:
            return
        if step_index in self._seen_steps or step_index in self._text_steps:
            return
        self._seen_steps.add(step_index)
        created_at = record.get(_CREATED_AT_FIELD)
        if not isinstance(created_at, str) or not created_at:
            from datetime import UTC, datetime

            created_at = datetime.now(tz=UTC).isoformat()
        self._on_thought(thinking, created_at)

    def _disable(self, cause: str, *, error: str | None = None) -> None:
        self._record_diagnostic(cause, error=error)
        self._disabled = True
        self._close_handle()

    def _record_diagnostic(self, cause: str, *, error: str | None = None) -> None:
        if self._diagnostic_recorded:
            return
        self._diagnostic_recorded = True
        extra: dict[str, Any] = {
            "conversation_id": self._conversation_id,
            "cause": cause,
        }
        if error:
            extra["error"] = error
        try:
            append_tool_call_collector_diagnostic(
                os.environ.get("SASE_ARTIFACTS_DIR"),
                reason=AGY_THINKING_TAIL_UNAVAILABLE,
                extra=extra,
            )
        except Exception:
            pass

    def _close_handle(self) -> None:
        handle = self._handle
        self._handle = None
        if handle is None:
            return
        try:
            handle.close()
        except Exception:
            pass


def truncate_agy_thinking(text: str, cap: int = _DISPLAY_THOUGHT_CAP) -> str:
    """Cut long display text at a paragraph or sentence boundary when possible."""
    cleaned = text.strip()
    if len(cleaned) <= cap:
        return cleaned
    prefix = cleaned[:cap]
    paragraph_matches = list(re.finditer(r"\n[ \t]*\n", prefix))
    if paragraph_matches:
        boundary = paragraph_matches[-1].start()
    else:
        sentence_matches = list(re.finditer(r"[.!?][\"')\]]*(?=[ \t\n])", prefix))
        boundary = sentence_matches[-1].end() if sentence_matches else cap
    excerpt = cleaned[:boundary].rstrip()
    if not excerpt:
        excerpt = cleaned[:cap].rstrip()
    return excerpt + "…"


__all__ = [
    "AGY_THINKING_TAIL_UNAVAILABLE",
    "AgyThinkingTail",
    "truncate_agy_thinking",
]
