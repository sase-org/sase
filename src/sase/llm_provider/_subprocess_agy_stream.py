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
3. ``tool`` terminal pairs write live ``tool_calls.jsonl`` rows with
   ``source="stream"``. ``ACTIVE`` opens the tool, while ``DONE`` and
   ``ERROR`` both close it: either terminal state with no earlier ``ACTIVE``
   still writes its ``ToolUse`` row first. A non-zero ``run_command`` exit,
   a set ``tool_info.error``, or an ``ERROR`` state marks the result
   ``failure`` even without populated error detail.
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

import os
import subprocess
from collections.abc import Callable

from ._subprocess_agy import AgyCycleResult, AgyTurnProgress
from ._subprocess_agy_stream_events import process_agy_json_line
from ._subprocess_agy_stream_state import (
    AGY_RUNTIME_NAME as AGY_RUNTIME_NAME,
    EVENT_INIT as EVENT_INIT,
    EVENT_RESULT as EVENT_RESULT,
    EVENT_STEP_UPDATE as EVENT_STEP_UPDATE,
    STATE_ACTIVE as STATE_ACTIVE,
    STATE_DONE as STATE_DONE,
    STATE_ERROR as STATE_ERROR,
    STEP_AGENT_RESPONSE as STEP_AGENT_RESPONSE,
    STEP_TOOL as STEP_TOOL,
    STEP_USER_INPUT as STEP_USER_INPUT,
    AgyStreamState,
    close_delta_chunk,
    write_tool_record,
)
from ._subprocess_artifacts import (
    append_stream_delta,
    open_live_reply_file,
    open_live_reply_timestamps_file,
    write_usage_artifact,
)
from ._subprocess_stream import append_error_events, stream_json_lines
from ._tool_call_common import base_stream_tool_call_record, summarize_tool_input
from ._tool_call_io import append_tool_call_collector_diagnostic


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
    state = AgyStreamState(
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
            lambda line: process_agy_json_line(line, state),
            suppress_output,
            on_tick=state.tick,
        )
    finally:
        _finish_thinking_tail(state)
        close_delta_chunk(state)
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


def _finish_thinking_tail(state: AgyStreamState) -> None:
    finish = getattr(state.thinking_tail, "finish", None)
    if callable(finish):
        try:
            finish()
        except Exception:
            pass


def _finalize_agy_usage(state: AgyStreamState) -> None:
    """Copy per-step usage when the result event did not supply totals."""
    if state.result_usage_seen:
        return
    state.usage_totals = dict(state.fallback_usage)


def _close_agy_live_files(state: AgyStreamState) -> None:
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


def _resolve_agy_content(state: AgyStreamState) -> str:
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
            close_delta_chunk(state)
            append_stream_delta(
                salvage,
                state.suppress_output,
                state.live_reply_file,
                state.timestamps_file,
                new_chunk=True,
            )
            close_delta_chunk(state)
            return salvage
    if not state.saw_result:
        append_tool_call_collector_diagnostic(
            os.environ.get("SASE_ARTIFACTS_DIR"),
            reason="agy_missing_result_event",
            extra={"streamed_deltas": 0},
        )
    return state.result_response or ""


def _compute_stream_progress(state: AgyStreamState) -> AgyTurnProgress | None:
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


def _finalize_pending_stream_tools(state: AgyStreamState) -> None:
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
        write_tool_record(record)
    state.pending_tools.clear()


__all__ = [
    "AGY_RUNTIME_NAME",
    "EVENT_INIT",
    "EVENT_RESULT",
    "EVENT_STEP_UPDATE",
    "STATE_ACTIVE",
    "STATE_DONE",
    "STATE_ERROR",
    "STEP_AGENT_RESPONSE",
    "STEP_TOOL",
    "STEP_USER_INPUT",
    "stream_and_parse_agy_json_output",
]
