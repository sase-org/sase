"""Shared state and cross-module primitives for the agy stream parser.

This module owns the pieces of ``_subprocess_agy_stream`` that more than
one new submodule needs: the stream accumulator, the stream constants, and
the two small artifact helpers called from both the event handlers and the
run orchestrator. Everything here uses a public name so sibling
``_subprocess_agy_stream*`` modules can import it without touching a
``_private`` symbol across files. Single-use helpers stay private in the
module that calls them.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import IO, Any

from ._subprocess_artifacts import initial_usage_totals
from ._tool_call_io import append_jsonl, append_tool_call_collector_diagnostic

AGY_RUNTIME_NAME = "agy"

EVENT_INIT = "init"
EVENT_STEP_UPDATE = "step_update"
EVENT_RESULT = "result"

STEP_AGENT_RESPONSE = "agent_response"
STEP_TOOL = "tool"
STEP_USER_INPUT = "user_input"

STATE_ACTIVE = "ACTIVE"
STATE_DONE = "DONE"
STATE_ERROR = "ERROR"


@dataclass
class AgyStreamState:
    """Mutable accumulator threaded through the per-line agy parser."""

    suppress_output: bool
    cwd: str | None = None
    live_reply_file: IO[str] | None = None
    timestamps_file: IO[str] | None = None
    conversation_id: str | None = None
    model_id: str | None = None
    # Step that owns the open ``live_reply.md`` chunk, or None when closed.
    # Stored as the raw ``step_index`` value so ACTIVE/DONE fragments of one
    # step coalesce and each step opens its own chunk.
    open_step: Any = None
    # Steps that streamed at least one text delta, as ``str(step_index)``.
    # The thoughts phase uses this set for dedup.
    text_steps: set[str] = field(default_factory=set)
    streamed_deltas: list[str] = field(default_factory=list)
    result_response: str | None = None
    result_status: str | None = None
    result_error: str | None = None
    saw_init: bool = False
    saw_result: bool = False
    saw_any_json: bool = False
    ignored_step_count: int = 0
    unknown_event_count: int = 0
    diagnostics: list[str] = field(default_factory=list)
    usage_totals: dict[str, int] = field(default_factory=initial_usage_totals)
    fallback_usage: dict[str, int] = field(default_factory=initial_usage_totals)
    result_usage_seen: bool = False
    tool_use_count: int = 0
    pending_tools: dict[str, dict[str, Any]] = field(default_factory=dict)
    start_order: list[tuple[str, str]] = field(default_factory=list)
    raw_stdout_lines: list[str] = field(default_factory=list)
    # Slot for the thoughts phase's tail (``AgyThinkingTail``). None until
    # that phase attaches it; every tail call below is guarded so the stream
    # path needs no rework when the tail lands.
    thinking_tail: Any | None = None
    on_tick: Callable[[], None] | None = None

    def tick(self) -> None:
        """Forward one stream-loop tick to the tail and the optional hook."""
        if self.on_tick is not None:
            try:
                self.on_tick()
            except Exception:
                pass
        tail = self.thinking_tail
        tick = getattr(tail, "tick", None)
        if callable(tick):
            try:
                tick()
            except Exception:
                pass


def close_delta_chunk(state: AgyStreamState) -> None:
    """Close the open ``live_reply.md`` chunk when one exists."""
    if state.open_step is None:
        return
    state.open_step = None
    if not state.suppress_output:
        import sys

        print(flush=True)


def write_tool_record(record: Mapping[str, Any]) -> None:
    """Append one ``tool_calls.jsonl`` row, recording write failures."""
    artifacts_dir = os.environ.get("SASE_ARTIFACTS_DIR")
    if not artifacts_dir:
        return
    try:
        from pathlib import Path

        append_jsonl(Path(artifacts_dir) / "tool_calls.jsonl", record)
    except Exception as exc:
        append_tool_call_collector_diagnostic(
            artifacts_dir,
            reason="agy_stream_tool_write_failed",
            raw_preview=str(exc),
        )


__all__ = [
    "AGY_RUNTIME_NAME",
    "AgyStreamState",
    "EVENT_INIT",
    "EVENT_RESULT",
    "EVENT_STEP_UPDATE",
    "STATE_ACTIVE",
    "STATE_DONE",
    "STATE_ERROR",
    "STEP_AGENT_RESPONSE",
    "STEP_TOOL",
    "STEP_USER_INPUT",
    "close_delta_chunk",
    "write_tool_record",
]
