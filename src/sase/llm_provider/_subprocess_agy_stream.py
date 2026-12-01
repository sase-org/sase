"""Antigravity (``agy --output-format stream-json``) subprocess parsing.

Every ``agy --print --output-format stream-json`` stdout line is one JSON
object with an ``event`` discriminator::

    {"event": "init", "conversation_id": "...",
     "init": {"model": "...", "cwd": "...", "tools": [...]}}
    {"event": "step_update",
     "step_update": {"step_index": 1, "state": "ACTIVE",
                     "step_type": "agent_response", "text_delta": "…"}}
    {"event": "result",
     "result": {"conversation_id": "...", "status": "SUCCESS",
                "response": "…", "usage": {...}}}

Human diagnostics go to stderr, so stdout is pure JSONL. The parser rules, in
priority order:

1. ``init`` records the conversation id and arms the live-reply files. It
   writes ``run_metadata.json`` with the agy conversation id and model.
2. ``agent_response`` ``text_delta`` fragments stream into ``live_reply.md``
   as one timestamped chunk per step (``ACTIVE`` and ``DONE`` fragments of one
   step coalesce). Deltas are salvage state: they rebuild a reply when no
   ``result`` arrives and are never returned otherwise.
3. ``tool`` ``ACTIVE``/``DONE`` pairs write live ``tool_calls.jsonl`` rows
   with ``source="stream"``. A ``DONE`` with no earlier ``ACTIVE`` still
   writes its ``ToolUse`` row first. A non-zero ``run_command`` exit or a set
   ``tool_info.error`` marks the result ``failure``.
4. ``result.response`` is the authoritative reply. Its ``usage`` maps into the
   shared keys and is written to ``usage.json``. When no result usage exists,
   per-step DONE usage is retained as the cycle totals. A failed
   ``result.status`` with no answer text is a run failure, surfaced through
   stderr so the retry and usage-limit matchers keep matching.
5. ``user_input`` and unknown ``step_type`` values are ignored (counted for
   diagnostics). Bad JSON and unknown ``event`` values never raise; they are
   recorded as bounded artifact diagnostics.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import IO, Any

from ._agy_thinking_tail import AgyThinkingTail, truncate_agy_thinking
from ._subprocess_agy import AgyCycleResult, AgyTurnProgress
from ._subprocess_artifacts import (
    append_stream_delta,
    initial_usage_totals,
    int_usage,
    open_codex_thinking_file,
    open_live_reply_file,
    open_live_reply_timestamps_file,
    write_run_metadata_artifact,
    write_usage_artifact,
)
from ._subprocess_diagnostics import record_stdout_json_decode_diagnostic
from ._subprocess_stream import append_error_events, stream_json_lines
from ._tool_call_agy import agy_display_tool_name, normalize_agy_tool_input
from ._tool_call_common import (
    base_stream_tool_call_record,
    summarize_tool_input,
    summarize_tool_response,
)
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

_MAX_SCHEMA_DIAGNOSTICS = 5
_MAX_RAW_STDOUT_SALVAGE_LINES = 200
_RUN_COMMAND_EXIT_RE = re.compile(r"Command exited with code (\d+)", re.IGNORECASE)

_schema_diagnostic_counts: dict[tuple[str, str], int] = {}


@dataclass
class _AgyStreamState:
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


def _drain_thinking_tail(state: _AgyStreamState) -> None:
    """Drain the thoughts tail so ``live_reply.md`` stays chronological."""
    drain = getattr(state.thinking_tail, "drain", None)
    if callable(drain):
        try:
            drain()
        except Exception:
            pass


def _finish_thinking_tail(state: _AgyStreamState) -> None:
    finish = getattr(state.thinking_tail, "finish", None)
    if callable(finish):
        try:
            finish()
        except Exception:
            pass


def stream_and_parse_agy_json_output(
    process: subprocess.Popen[str],
    suppress_output: bool = False,
    *,
    cwd: str | None = None,
    on_tick: Callable[[], None] | None = None,
) -> AgyCycleResult:
    """Stream ``agy --output-format stream-json`` events into artifacts.

    Returns one :class:`AgyCycleResult` with the authoritative content,
    stderr, exit code, usage totals, conversation id, and stream-derived
    structural progress. Never raises on malformed stream data.
    """
    state = _AgyStreamState(
        suppress_output=suppress_output,
        cwd=cwd,
        live_reply_file=open_live_reply_file(),
        timestamps_file=open_live_reply_timestamps_file(),
        on_tick=on_tick,
    )
    content = ""
    try:
        stderr_content, return_code = stream_json_lines(
            process,
            lambda line: _process_agy_json_line(line, state),
            suppress_output,
            on_tick=state.tick,
        )
    finally:
        _finish_thinking_tail(state)
        _close_delta_chunk(state)
        try:
            content = _resolve_agy_content(state)
            _finalize_agy_usage(state)
        finally:
            _close_agy_live_files(state)

    progress = _compute_stream_progress(state)
    _finalize_pending_stream_tools(state)
    write_usage_artifact(state.usage_totals)
    stderr_content = append_error_events(stderr_content, return_code, state.diagnostics)
    # A failed result.status with no answer must still reach stderr on exit 0
    # so the caller can raise and the retry/usage-limit matchers keep working.
    if (
        return_code == 0
        and state.result_status is not None
        and state.result_status != "SUCCESS"
        and not content.strip()
    ):
        detail = state.result_error or state.result_status
        failure_note = f"[agy] result {state.result_status}: {detail}"
        if failure_note not in stderr_content:
            stderr_content = (
                f"{stderr_content}\n{failure_note}" if stderr_content else failure_note
            )
    return AgyCycleResult(
        content=content,
        stderr=stderr_content,
        return_code=return_code,
        usage=dict(state.usage_totals),
        conversation_id=state.conversation_id,
        progress=progress,
    )


def _process_agy_json_line(line: str, state: _AgyStreamState) -> None:
    """Parse one ``agy --output-format stream-json`` JSONL record."""
    stripped = line.strip()
    if not stripped:
        return
    try:
        event = json.loads(stripped)
    except json.JSONDecodeError as exc:
        if len(state.raw_stdout_lines) < _MAX_RAW_STDOUT_SALVAGE_LINES:
            state.raw_stdout_lines.append(stripped + "\n")
        record_stdout_json_decode_diagnostic(AGY_RUNTIME_NAME, stripped, exc)
        _record_schema_diagnostic(
            reason="agy_stdout_envelope_unparsed",
            raw_preview=stripped,
            extra={"error": exc.msg},
        )
        return
    if not isinstance(event, Mapping):
        return
    state.saw_any_json = True
    event_type = event.get("event")
    if not isinstance(event_type, str):
        _record_schema_diagnostic(
            reason="agy_unknown_event",
            raw_preview=stripped,
            extra={"event": event.get("event")},
        )
        state.unknown_event_count += 1
        return
    if event_type == EVENT_INIT:
        _handle_init(event, state)
    elif event_type == EVENT_STEP_UPDATE:
        _handle_step_update(event, state)
    elif event_type == EVENT_RESULT:
        _handle_result(event, state)
    else:
        state.unknown_event_count += 1
        _record_schema_diagnostic(
            reason="agy_unknown_event",
            raw_preview=stripped,
            extra={"event": event_type},
        )


def _handle_init(event: Mapping[str, Any], state: _AgyStreamState) -> None:
    conversation_id = event.get("conversation_id")
    if isinstance(conversation_id, str) and conversation_id:
        state.conversation_id = conversation_id
    init = event.get("init")
    model: str | None = None
    if isinstance(init, Mapping):
        raw_model = init.get("model")
        if isinstance(raw_model, str) and raw_model:
            model = raw_model
    if model:
        state.model_id = model
    state.saw_init = True
    fields: dict[str, object] = {"runtime": AGY_RUNTIME_NAME}
    if state.conversation_id:
        fields["agy_conversation_id"] = state.conversation_id
    if model:
        fields["model_id"] = model
    try:
        write_run_metadata_artifact(fields)
    except Exception:
        pass
    if (
        state.live_reply_file is not None
        and state.conversation_id
        and state.thinking_tail is None
    ):
        state.thinking_tail = AgyThinkingTail(
            state.conversation_id,
            lambda text, timestamp: _append_agy_thought(text, timestamp, state),
            text_steps=state.text_steps,
        )


def _append_agy_thought(text: str, timestamp: str, state: _AgyStreamState) -> None:
    """Write one display-capped thought chunk and its full raw artifact row."""
    display_text = truncate_agy_thinking(text)
    blockquote = "\n".join(f"> {line}" for line in display_text.split("\n"))
    _close_delta_chunk(state)
    append_stream_delta(
        blockquote,
        state.suppress_output,
        state.live_reply_file,
        state.timestamps_file,
        new_chunk=True,
    )
    if not state.suppress_output:
        # Thought chunks do not use ``open_step``; close their console line
        # directly after the artifact chunk has been flushed.
        print(flush=True)

    thinking_file = open_codex_thinking_file()
    if thinking_file is None:
        return
    try:
        thinking_file.write(json.dumps({"text": text, "timestamp": timestamp}) + "\n")
        thinking_file.flush()
    finally:
        thinking_file.close()


def _handle_step_update(event: Mapping[str, Any], state: _AgyStreamState) -> None:
    payload = event.get("step_update")
    if not isinstance(payload, Mapping):
        _record_schema_diagnostic(
            reason="agy_step_update_malformed",
            raw_preview=json.dumps(event)[:240],
            extra={"missing": "step_update"},
        )
        return
    step_type = payload.get("step_type")
    if not isinstance(step_type, str):
        _record_schema_diagnostic(
            reason="agy_step_update_malformed",
            raw_preview=json.dumps(event)[:240],
            extra={"missing": "step_type"},
        )
        return
    if step_type == STEP_AGENT_RESPONSE:
        _handle_agent_response(payload, state)
    elif step_type == STEP_TOOL:
        _handle_tool_step(payload, state)
    else:
        state.ignored_step_count += 1


def _handle_agent_response(payload: Mapping[str, Any], state: _AgyStreamState) -> None:
    step_index = payload.get("step_index")
    text = payload.get("text_delta")
    usage = payload.get("usage")
    if isinstance(usage, Mapping) and payload.get("state") == STATE_DONE:
        _accumulate_agy_usage(usage, state.fallback_usage)
    if not isinstance(text, str) or not text:
        if payload.get("state") == STATE_DONE and step_index is not None:
            if state.open_step == step_index:
                _close_delta_chunk(state)
        return
    # Make the same-step exclusion visible to the tail before draining it for
    # this answer delta.
    state.text_steps.add(str(step_index))
    _drain_thinking_tail(state)
    new_chunk = state.open_step != step_index
    if new_chunk:
        _close_delta_chunk(state)
        state.open_step = step_index
    state.streamed_deltas.append(text)
    append_stream_delta(
        text,
        state.suppress_output,
        state.live_reply_file,
        state.timestamps_file,
        new_chunk=new_chunk,
    )
    if payload.get("state") == STATE_DONE and state.open_step == step_index:
        _close_delta_chunk(state)


def _handle_tool_step(payload: Mapping[str, Any], state: _AgyStreamState) -> None:
    step_index = payload.get("step_index")
    tool_name = payload.get("tool_name")
    if not isinstance(tool_name, str) or not tool_name:
        tool_info = payload.get("tool_info")
        if isinstance(tool_info, Mapping):
            nested = tool_info.get("name")
            if isinstance(nested, str) and nested:
                tool_name = nested
    if not isinstance(tool_name, str) or not tool_name:
        state.ignored_step_count += 1
        return
    tool_state = payload.get("state")
    tool_info = (
        payload.get("tool_info")
        if isinstance(payload.get("tool_info"), Mapping)
        else {}
    )
    assert isinstance(tool_info, Mapping)
    conversation_id = state.conversation_id or _string_or_none(
        payload.get("conversation_id")
    )
    tool_use_id = (
        f"{conversation_id}:{step_index}"
        if conversation_id is not None and step_index is not None
        else f"agy:{step_index}"
    )
    if tool_state == STATE_ACTIVE:
        _append_stream_tool_use(state, tool_name, tool_use_id, tool_info)
    elif tool_state == STATE_DONE:
        _append_stream_tool_result(state, tool_name, tool_use_id, tool_info, payload)
    else:
        # Unknown tool state: count it but never fail the run.
        state.ignored_step_count += 1
        _record_schema_diagnostic(
            reason="agy_tool_state_unknown",
            raw_preview=json.dumps(payload)[:240],
            extra={"tool_state": tool_state},
        )


def _append_stream_tool_use(
    state: _AgyStreamState,
    raw_tool_name: str,
    tool_use_id: str,
    tool_info: Mapping[str, Any],
) -> None:
    display_name = agy_display_tool_name(raw_tool_name)
    params = tool_info.get("parameters")
    normalized = (
        dict(normalize_agy_tool_input(params, raw_tool_name))
        if isinstance(params, Mapping)
        else {}
    )
    # A repeated ACTIVE for the same id is a retry, not a new tool.
    is_new = tool_use_id not in state.pending_tools
    state.pending_tools[tool_use_id] = {
        "raw_tool_name": raw_tool_name,
        "display_name": display_name,
        "params": normalized,
    }
    if is_new:
        state.tool_use_count += 1
        state.start_order.append((tool_use_id, raw_tool_name))
    record = base_stream_tool_call_record(
        AGY_RUNTIME_NAME,
        "ToolUse",
        "pending",
        source="stream",
        tool_name=display_name,
        tool_use_id=tool_use_id,
        session_id=state.conversation_id,
        cwd=state.cwd,
    )
    record["tool_input_summary"] = summarize_tool_input(display_name, normalized)
    record["tool_response_summary"] = {}
    _write_tool_record(record)


def _append_stream_tool_result(
    state: _AgyStreamState,
    raw_tool_name: str,
    tool_use_id: str,
    tool_info: Mapping[str, Any],
    payload: Mapping[str, Any],
) -> None:
    if tool_use_id not in state.pending_tools:
        # DONE with no earlier ACTIVE: write the ToolUse row first.
        _append_stream_tool_use(state, raw_tool_name, tool_use_id, tool_info)
    pending = state.pending_tools.get(tool_use_id, {})
    display_name = str(
        pending.get("display_name") or agy_display_tool_name(raw_tool_name)
    )
    normalized = pending.get("params", {})
    if not isinstance(normalized, Mapping):
        normalized = {}
    output = tool_info.get("output")
    error = tool_info.get("error")
    output_text = output if isinstance(output, str) else ""
    error_text = error if isinstance(error, str) and error else ""
    if not error_text and isinstance(error, Mapping):
        error_text = str(error.get("message") or error.get("error") or "")
    is_failure = bool(error_text) or _run_command_failed(raw_tool_name, output_text)
    status = "failure" if is_failure else "success"
    response = _stream_tool_response(display_name, output_text, error_text, is_failure)
    record = base_stream_tool_call_record(
        AGY_RUNTIME_NAME,
        "ToolResult",
        status,
        source="stream",
        tool_name=display_name,
        tool_use_id=tool_use_id,
        session_id=state.conversation_id,
        cwd=state.cwd,
    )
    record["tool_input_summary"] = summarize_tool_input(display_name, normalized)
    record["tool_response_summary"] = summarize_tool_response(
        tool_name=display_name,
        tool_response=response,
        is_error=is_failure,
    )
    duration_ms = _duration_ms(payload.get("duration_seconds"))
    if duration_ms is not None:
        record["duration_ms"] = duration_ms
    _write_tool_record(record)
    state.pending_tools.pop(tool_use_id, None)


def _handle_result(event: Mapping[str, Any], state: _AgyStreamState) -> None:
    payload = event.get("result")
    if not isinstance(payload, Mapping):
        _record_schema_diagnostic(
            reason="agy_result_malformed",
            raw_preview=json.dumps(event)[:240],
            extra={"missing": "result"},
        )
        return
    _drain_thinking_tail(state)
    state.saw_result = True
    conversation_id = payload.get("conversation_id")
    if (
        isinstance(conversation_id, str)
        and conversation_id
        and not state.conversation_id
    ):
        state.conversation_id = conversation_id
    response = payload.get("response")
    if isinstance(response, str):
        state.result_response = response
    status = payload.get("status")
    if isinstance(status, str):
        state.result_status = status
    error = payload.get("error")
    if isinstance(error, str) and error:
        state.result_error = error
    finished = payload.get("finished_reason")
    if isinstance(finished, str) and finished:
        state.result_error = state.result_error or finished
    usage = payload.get("usage")
    if isinstance(usage, Mapping):
        totals = initial_usage_totals()
        _accumulate_agy_usage(usage, totals)
        state.usage_totals = totals
        state.result_usage_seen = True
    else:
        state.usage_totals = dict(state.fallback_usage)
    if state.result_status is not None and state.result_status != "SUCCESS":
        detail = state.result_error or state.result_status
        state.diagnostics.append(f"[agy] result {state.result_status}: {detail}")
    elif state.result_error:
        state.diagnostics.append(
            f"[agy] result {state.result_status}: {state.result_error}"
        )
    # No text streamed but the result carries an answer: write it as one
    # closed chunk so live_reply.md is never empty on success.
    if not state.streamed_deltas and state.result_response:
        _close_delta_chunk(state)
        append_stream_delta(
            state.result_response,
            state.suppress_output,
            state.live_reply_file,
            state.timestamps_file,
            new_chunk=True,
        )
        _close_delta_chunk(state)


def _finalize_agy_usage(state: _AgyStreamState) -> None:
    """Copy per-step usage when the result event did not supply totals."""
    if state.result_usage_seen:
        return
    state.usage_totals = dict(state.fallback_usage)


def _close_agy_live_files(state: _AgyStreamState) -> None:
    if state.live_reply_file is not None:
        try:
            state.live_reply_file.close()
        except OSError:
            pass
        state.live_reply_file = None
    if state.timestamps_file is not None:
        try:
            state.timestamps_file.close()
        except OSError:
            pass
        state.timestamps_file = None


def _resolve_agy_content(state: _AgyStreamState) -> str:
    """Return the authoritative reply, preferring ``result.response``."""
    if isinstance(state.result_response, str) and state.result_response:
        return state.result_response
    if state.streamed_deltas:
        if not state.saw_result:
            append_tool_call_collector_diagnostic(
                os.environ.get("SASE_ARTIFACTS_DIR"),
                reason="agy_missing_result_event",
                extra={"streamed_deltas": len(state.streamed_deltas)},
            )
        return "".join(state.streamed_deltas)
    if not state.saw_any_json:
        salvage = "".join(state.raw_stdout_lines).strip()
        if salvage:
            append_tool_call_collector_diagnostic(
                os.environ.get("SASE_ARTIFACTS_DIR"),
                reason="agy_stream_flag_ignored",
                extra={"salvage_chars": len(salvage)},
            )
            _close_delta_chunk(state)
            append_stream_delta(
                salvage,
                state.suppress_output,
                state.live_reply_file,
                state.timestamps_file,
                new_chunk=True,
            )
            _close_delta_chunk(state)
            return salvage
    if not state.saw_result:
        append_tool_call_collector_diagnostic(
            os.environ.get("SASE_ARTIFACTS_DIR"),
            reason="agy_missing_result_event",
            extra={"streamed_deltas": 0},
        )
    return state.result_response or ""


def _compute_stream_progress(state: _AgyStreamState) -> AgyTurnProgress | None:
    """Derive structural progress from the stream's own tool lifecycle."""
    if state.tool_use_count == 0:
        # Zero tools: fall back to today's text heuristic. A tool-less
        # one-shot prompt must not read as no-progress.
        return None
    if state.pending_tools:
        last_id, last_raw = state.start_order[-1] if state.start_order else ("", "")
        if last_raw == "run_command" and last_id in state.pending_tools:
            return AgyTurnProgress(
                no_progress=True,
                reason="stream_pending_run_command",
                tool_use_count=state.tool_use_count,
            )
        # Some other tool is still pending at EOF/result: treat it like a
        # pending run_command so the turn continues rather than dropping
        # work the CLI was still doing.
        return AgyTurnProgress(
            no_progress=True,
            reason="stream_pending_run_command",
            tool_use_count=state.tool_use_count,
        )
    return AgyTurnProgress(
        no_progress=False,
        reason="stream_progress",
        tool_use_count=state.tool_use_count,
    )


def _finalize_pending_stream_tools(state: _AgyStreamState) -> None:
    """Append ``interrupted`` rows for tools still pending at stream close."""
    if not state.pending_tools:
        return
    from datetime import UTC, datetime

    completed_at = datetime.now(tz=UTC).isoformat()
    for tool_use_id, pending in list(state.pending_tools.items()):
        display_name = str(pending.get("display_name") or "tool")
        record = base_stream_tool_call_record(
            AGY_RUNTIME_NAME,
            "ToolResult",
            "interrupted",
            source="stream",
            tool_name=display_name,
            tool_use_id=tool_use_id,
            session_id=state.conversation_id,
            cwd=state.cwd,
        )
        record.update(
            {
                "recorded_at": completed_at,
                "completed_at": completed_at,
                "is_interrupt": True,
                "tool_input_summary": summarize_tool_input(
                    display_name, pending.get("params", {})
                ),
                "tool_response_summary": {"interrupted": True},
            }
        )
        _write_tool_record(record)
    state.pending_tools.clear()


def _close_delta_chunk(state: _AgyStreamState) -> None:
    if state.open_step is None:
        return
    state.open_step = None
    if not state.suppress_output:
        import sys

        print(flush=True)


def _record_schema_diagnostic(
    *,
    reason: str,
    raw_preview: str = "",
    extra: Mapping[str, Any] | None = None,
) -> None:
    artifacts_dir = os.environ.get("SASE_ARTIFACTS_DIR")
    if not artifacts_dir:
        return
    key = (artifacts_dir, reason)
    count = _schema_diagnostic_counts.get(key, 0)
    if count >= _MAX_SCHEMA_DIAGNOSTICS:
        return
    _schema_diagnostic_counts[key] = count + 1
    append_tool_call_collector_diagnostic(
        artifacts_dir,
        reason=reason,
        raw_preview=raw_preview,
        extra=dict(extra) if extra else None,
    )


def _write_tool_record(record: Mapping[str, Any]) -> None:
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


def _accumulate_agy_usage(usage: Mapping[str, Any], totals: dict[str, int]) -> None:
    totals["input_tokens"] += int_usage(usage.get("input_tokens"))
    totals["output_tokens"] += int_usage(usage.get("output_tokens"))
    totals["cache_read_input_tokens"] += int_usage(
        usage.get("cache_read_tokens", usage.get("cache_read_input_tokens", 0))
    )
    # The stream never reports created cache tokens; keep the shared key at 0
    # unless a future build sends it.
    totals["cache_creation_input_tokens"] += int_usage(
        usage.get("cache_creation_input_tokens", 0)
    )


def _run_command_failed(raw_tool_name: str, output: str) -> bool:
    if raw_tool_name != "run_command" or not output:
        return False
    match = _RUN_COMMAND_EXIT_RE.search(output)
    return match is not None and match.group(1) != "0"


def _stream_tool_response(
    display_name: str, output: str, error: str, is_failure: bool
) -> Mapping[str, Any]:
    if error:
        return {"error": error, "success": False}
    response: dict[str, Any] = {"success": not is_failure}
    if display_name == "Read":
        response["content"] = output
    elif display_name in {"Write", "Edit"}:
        response["result"] = output
    else:
        response["output"] = output
    return response


def _duration_ms(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return max(int(value * 1000), 0)
    return None


def _string_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


__all__ = [
    "AGY_RUNTIME_NAME",
    "EVENT_INIT",
    "EVENT_RESULT",
    "EVENT_STEP_UPDATE",
    "STATE_ACTIVE",
    "STATE_DONE",
    "STEP_AGENT_RESPONSE",
    "STEP_TOOL",
    "STEP_USER_INPUT",
    "stream_and_parse_agy_json_output",
]
