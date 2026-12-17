"""Agy ``stream-json`` per-line event handlers.

Owns the JSONL dispatcher plus every ``init`` / ``step_update`` / ``result``
handler and the stream tool-record builders. The run orchestrator in
``_subprocess_agy_stream`` drives these through the single public entry
point :func:`process_agy_json_line`; every other helper here stays private
to this file. Shared state and artifact primitives come from
``_subprocess_agy_stream_state`` via public names only.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from typing import Any

from ._agy_thinking_tail import AgyThinkingTail, truncate_agy_thinking
from ._subprocess_agy_stream_state import (
    AGY_RUNTIME_NAME,
    EVENT_INIT,
    EVENT_RESULT,
    EVENT_STEP_UPDATE,
    STATE_ACTIVE,
    STATE_DONE,
    STATE_ERROR,
    STEP_AGENT_RESPONSE,
    STEP_TOOL,
    AgyStreamState,
    close_delta_chunk,
    write_tool_record,
)
from ._subprocess_artifacts import (
    append_stream_delta,
    initial_usage_totals,
    int_usage,
    open_codex_thinking_file,
    write_run_metadata_artifact,
)
from ._subprocess_diagnostics import record_stdout_json_decode_diagnostic
from ._tool_call_agy import agy_display_tool_name, normalize_agy_tool_input
from ._tool_call_common import (
    base_stream_tool_call_record,
    summarize_tool_input,
    summarize_tool_response,
)
from ._tool_call_io import append_tool_call_collector_diagnostic

_MAX_SCHEMA_DIAGNOSTICS = 5
_MAX_RAW_STDOUT_SALVAGE_LINES = 200
_RUN_COMMAND_EXIT_RE = re.compile(r"Command exited with code (\d+)", re.IGNORECASE)

_schema_diagnostic_counts: dict[tuple[str, str], int] = {}


def process_agy_json_line(line: str, state: AgyStreamState) -> None:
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


def _drain_thinking_tail(state: AgyStreamState) -> None:
    """Drain the thoughts tail so ``live_reply.md`` stays chronological."""
    drain = getattr(state.thinking_tail, "drain", None)
    if callable(drain):
        try:
            drain()
        except Exception:
            pass


def _handle_init(event: Mapping[str, Any], state: AgyStreamState) -> None:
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


def _append_agy_thought(text: str, timestamp: str, state: AgyStreamState) -> None:
    """Write one display-capped thought chunk and its full raw artifact row."""
    display_text = truncate_agy_thinking(text)
    blockquote = "\n".join(f"> {line}" for line in display_text.split("\n"))
    close_delta_chunk(state)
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


def _handle_step_update(event: Mapping[str, Any], state: AgyStreamState) -> None:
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


def _handle_agent_response(payload: Mapping[str, Any], state: AgyStreamState) -> None:
    step_index = payload.get("step_index")
    text = payload.get("text_delta")
    usage = payload.get("usage")
    if isinstance(usage, Mapping) and payload.get("state") == STATE_DONE:
        _accumulate_agy_usage(usage, state.fallback_usage)
    if not isinstance(text, str) or not text:
        if payload.get("state") == STATE_DONE and step_index is not None:
            if state.open_step == step_index:
                close_delta_chunk(state)
        return
    # Make the same-step exclusion visible to the tail before draining it for
    # this answer delta.
    state.text_steps.add(str(step_index))
    _drain_thinking_tail(state)
    new_chunk = state.open_step != step_index
    if new_chunk:
        close_delta_chunk(state)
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
        close_delta_chunk(state)


def _handle_tool_step(payload: Mapping[str, Any], state: AgyStreamState) -> None:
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
    elif tool_state in (STATE_DONE, STATE_ERROR):
        _append_stream_tool_result(
            state,
            tool_name,
            tool_use_id,
            tool_info,
            payload,
            force_failure=tool_state == STATE_ERROR,
        )
    else:
        # Unknown tool state: count it but never fail the run.
        state.ignored_step_count += 1
        _record_schema_diagnostic(
            reason="agy_tool_state_unknown",
            raw_preview=json.dumps(payload)[:240],
            extra={"tool_state": tool_state},
        )


def _append_stream_tool_use(
    state: AgyStreamState,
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
    write_tool_record(record)


def _append_stream_tool_result(
    state: AgyStreamState,
    raw_tool_name: str,
    tool_use_id: str,
    tool_info: Mapping[str, Any],
    payload: Mapping[str, Any],
    *,
    force_failure: bool = False,
) -> None:
    if tool_use_id not in state.pending_tools:
        # DONE/ERROR with no earlier ACTIVE: write the ToolUse row first.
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
    is_failure = (
        force_failure
        or bool(error_text)
        or _run_command_failed(raw_tool_name, output_text)
    )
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
    write_tool_record(record)
    state.pending_tools.pop(tool_use_id, None)


def _handle_result(event: Mapping[str, Any], state: AgyStreamState) -> None:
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
        close_delta_chunk(state)
        append_stream_delta(
            state.result_response,
            state.suppress_output,
            state.live_reply_file,
            state.timestamps_file,
            new_chunk=True,
        )
        close_delta_chunk(state)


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
    "process_agy_json_line",
]
