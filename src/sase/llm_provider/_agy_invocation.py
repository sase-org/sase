"""Antigravity invocation flow, print-mode wrapping, and no-progress recovery."""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

from sase.env_contracts import WORKSPACE_PIN_ENV_VARS
from sase.output import provider_timer

from ._agy_cli import AGY_PRINT_MODE_DIRECTIVE, resolve_agy_executable
from ._agy_subprocess import AgySubprocessMixin
from ._effort_args import effort_cli_args
from ._subprocess import final_submission_signature
from ._wait_guard import (
    log_wait_guard as _log_agy_wait_guard,
    staged_handoff_blocks_continuation as _agy_staged_handoff_blocks_continuation,
)
from ._subprocess_agy import (
    AgyTurnProgress,
    agy_supports_stream_json,
    analyze_agy_turn_progress,
    append_agy_tool_call_events,
    prepare_agy_tool_call_extraction,
)
from ._subprocess_artifacts import initial_usage_totals
from .base import LLMProvider
from .types import InvokeResult, LLMInvocationError, LLMInvocationOptions, ModelTier

_AGY_PRINT_TIMEOUT_ENV = "SASE_AGY_PRINT_TIMEOUT"
_AGY_MAX_NO_PROGRESS_CONTINUATIONS_ENV = "SASE_AGY_MAX_NO_PROGRESS_CONTINUATIONS"
# Antigravity's built-in `--print-timeout` default is 5m, which is far too
# short for long agentic SASE runs. Default to a generous, overridable window;
# the value is a Go duration string as accepted by `agy --print-timeout`.
_DEFAULT_PRINT_TIMEOUT = "24h"
_DEFAULT_MAX_NO_PROGRESS_CONTINUATIONS = 2
# Linux rejects a single argv element above 128 KiB. Keep SASE's guard below
# that so `agy --print <prompt>` fails with an actionable error before exec.
_AGY_PRINT_PROMPT_ARGV_BYTE_LIMIT = 120 * 1024
_AGY_WORKSPACE_ENV_VARS = WORKSPACE_PIN_ENV_VARS
_NO_PROGRESS_CONTINUATION_NUDGE = (
    "You described a plan or a wait state but did not carry the task through. "
    "Do not restate the plan. Run your tools synchronously now to execute each "
    "step, then output the final answer directly."
)
_NO_PROGRESS_INTENTION_LINE_RE = re.compile(
    r"^\s*(?:[-*]\s*)?"
    r"(?:next,\s*)?"
    r"(?:i will|i'll|i am going to|i'm going to|let me|i need to|i plan to)\b",
    re.IGNORECASE,
)
_NO_PROGRESS_FUTURE_RE = re.compile(
    r"\b(?:i will|i'll|i am going to|i'm going to|let me|i need to|i plan to)\b",
    re.IGNORECASE,
)
_NO_PROGRESS_WAIT_RE = re.compile(
    r"\b(?:wait(?:ing)?|paus(?:e|ing)|please approve|approve the command|"
    r"will be notified|notify me|background(?:ed)?|async task|"
    r"command execution to complete|stop calling tools)\b",
    re.IGNORECASE,
)
_NO_PROGRESS_COMPLETION_RE = re.compile(
    r"\b(?:implemented|fixed|updated|created|wrote|verified|completed|done)\b"
    r"|(?:^|\n)\s*(?:summary|recommendation|findings|result)s?:"
    r"|\bi recommend\b"
    r"|\btests?:\s*(?:pass|passed|not run)",
    re.IGNORECASE,
)


def _agy_print_timeout() -> str:
    """Return the `agy --print-timeout` duration (Go duration string)."""
    return os.environ.get(_AGY_PRINT_TIMEOUT_ENV, _DEFAULT_PRINT_TIMEOUT)


def _agy_max_no_progress_continuations() -> int:
    """Return the bounded no-progress continuation budget."""
    raw_value = os.environ.get(_AGY_MAX_NO_PROGRESS_CONTINUATIONS_ENV)
    if raw_value is None:
        return _DEFAULT_MAX_NO_PROGRESS_CONTINUATIONS
    try:
        return max(0, int(raw_value))
    except ValueError:
        return _DEFAULT_MAX_NO_PROGRESS_CONTINUATIONS


def _resolve_agy_workspace_dir() -> str:
    """Resolve the workspace Antigravity should be pinned to."""
    for env_name in _AGY_WORKSPACE_ENV_VARS:
        value = os.environ.get(env_name)
        if value:
            candidate = Path(value).expanduser().resolve(strict=False)
            if candidate.is_dir():
                return str(candidate)
    return str(Path.cwd().resolve())


def _validate_print_prompt_argv_transport(prompt: str) -> None:
    """Reject prompts too large for Antigravity's current argv transport."""
    prompt_bytes = len(prompt.encode("utf-8"))
    if prompt_bytes <= _AGY_PRINT_PROMPT_ARGV_BYTE_LIMIT:
        return

    raise LLMInvocationError(
        "Antigravity (`agy`) prompt is too large for SASE's argv transport: "
        f"{prompt_bytes} UTF-8 bytes exceeds the "
        f"{_AGY_PRINT_PROMPT_ARGV_BYTE_LIMIT}-byte guard. The current "
        "Antigravity CLI requires `agy --print` prompts to be sent as one "
        "argv element; it does not document a stable stdin/prompt-file "
        "contract that SASE can use as a fallback. Reduce the prompt size or "
        "use a stdin-capable provider until upstream adds a non-argv prompt "
        "transport."
    )


def _wrap_agy_print_prompt(prompt: str) -> str:
    """Wrap the user prompt with Antigravity print-mode safety guidance."""
    return f"{AGY_PRINT_MODE_DIRECTIVE}\n\n--- User Prompt ---\n{prompt}"


def _build_no_progress_continuation_prompt(
    original_prompt: str,
    work_so_far: str,
) -> str:
    """Build the accumulated-context restart prompt for no-progress recovery."""
    previous = work_so_far.strip() or "(none)"
    return (
        f"{original_prompt}\n\n"
        f"--- Work So Far ---\n{previous}\n\n"
        f"--- Required Continuation ---\n{_NO_PROGRESS_CONTINUATION_NUDGE}"
    )


def _join_response_parts(left: str, right: str) -> str:
    """Join non-empty response fragments using SASE's provider convention."""
    return (left + "\n\n" + right.strip()).strip()


def _classify_agy_no_progress(
    content: str,
    structural_progress: AgyTurnProgress | None,
) -> tuple[bool, str]:
    """Classify whether one ``agy --print`` turn should be accepted."""
    if not content.strip():
        return True, "empty_stdout"

    if structural_progress is not None:
        if structural_progress.no_progress:
            return True, structural_progress.reason
        return False, structural_progress.reason

    if _looks_like_no_progress(content):
        return True, "planning_only_text"
    return False, "text_progress"


def _looks_like_no_progress(content: str) -> bool:
    """Conservative text fallback for planning-only/waiting ``agy`` replies."""
    stripped = content.strip()
    if not stripped:
        return True

    tail = stripped[-700:]
    has_wait_signal = bool(_NO_PROGRESS_WAIT_RE.search(tail))
    if _NO_PROGRESS_COMPLETION_RE.search(stripped) and not has_wait_signal:
        return False

    lines = [line for line in stripped.splitlines() if line.strip()]
    if not lines:
        return True

    intention_lines = sum(
        1 for line in lines if _NO_PROGRESS_INTENTION_LINE_RE.search(line)
    )
    future_mentions = len(_NO_PROGRESS_FUTURE_RE.findall(stripped))
    word_count = len(re.findall(r"\w+", stripped))
    dominated_by_intentions = (
        future_mentions >= 2 or intention_lines / max(1, len(lines)) >= 0.5
    )
    low_substance = word_count < 70

    return dominated_by_intentions and (has_wait_signal or low_substance)


def _log_interrupt(message: str | None, cycle: int) -> None:
    """Append an interrupt entry to the artifacts directory."""
    artifacts_dir = os.environ.get("SASE_ARTIFACTS_DIR")
    if not artifacts_dir:
        return
    log_path = Path(artifacts_dir) / "interrupt_log.jsonl"
    try:
        with open(log_path, "a", encoding="utf-8") as f:
            json.dump(
                {"message": message, "timestamp": time.time(), "cycle": cycle},
                f,
            )
            f.write("\n")
    except OSError:
        pass


class AgyInvocationMixin(AgySubprocessMixin, LLMProvider):
    """Methods that build and run an Antigravity invocation."""

    _pending_interrupt_message: str | None = None

    def invocation_option_args(self, options: LLMInvocationOptions | None) -> list[str]:
        """Reject explicit effort; skip a config default (``agy`` has none).

        Antigravity exposes no reasoning-effort mechanism today, so the
        supported map is empty: an explicit ``%effort`` raises while a
        config-default effort is logged and skipped.
        """
        return effort_cli_args(
            options, provider_label="Antigravity (agy)", supported={}
        )

    def invoke(
        self,
        prompt: str,
        *,
        model_tier: ModelTier,
        suppress_output: bool = False,
        model_override: str | None = None,
        options: LLMInvocationOptions | None = None,
    ) -> InvokeResult:
        """Invoke the Antigravity CLI with the given prompt.

        Args:
            prompt: The preprocessed prompt to send.
            model_tier: Which model tier to resolve when no override is given.
            suppress_output: If True, suppress real-time output to console.
            model_override: If set, use this model name directly.
            options: Resolved per-invocation options. Antigravity supports no
                reasoning effort, so an explicit effort raises here before any
                subprocess launches; a config-default effort is skipped.

        Returns:
            An ``InvokeResult`` with the response text. Stream-json mode
            (agy >= 1.1.15) returns accumulated token usage; the text
            fallback below that floor returns ``usage=None``.

        Raises:
            subprocess.CalledProcessError: If the ``agy`` process fails,
                including an exit-0 run whose stream ``result.status`` failed
                with no answer text.
            FileNotFoundError: If the ``agy`` executable cannot be launched.
            LLMInvocationError: If an explicit reasoning effort is requested
                (Antigravity cannot honor any effort level).
        """
        agy_bin = resolve_agy_executable()
        model = (
            model_override if model_override else self.resolve_model_name(model_tier)
        )
        workspace_dir = _resolve_agy_workspace_dir()
        stream_mode = agy_supports_stream_json(agy_bin)

        base_args = [
            agy_bin,
            "--print-timeout",
            _agy_print_timeout(),
            "--model",
            model,
            "--dangerously-skip-permissions",
            "--add-dir",
            workspace_dir,
        ]
        if stream_mode:
            base_args.extend(["--output-format", "stream-json"])

        base_args.extend(self.invocation_option_args(options))

        if model_tier == "large":
            extra_args_env = os.environ.get(
                "SASE_LLM_LARGE_ARGS", os.environ.get("SASE_AGY_LARGE_ARGS")
            )
        else:
            extra_args_env = os.environ.get(
                "SASE_LLM_SMALL_ARGS", os.environ.get("SASE_AGY_SMALL_ARGS")
            )

        if extra_args_env:
            for arg in extra_args_env.split():
                base_args.append(arg)

        timer_context = (
            provider_timer("Waiting for Antigravity") if not suppress_output else None
        )

        current_prompt = prompt
        accumulated_response = ""
        total_usage = initial_usage_totals()
        cycle = 0
        no_progress_continuations = 0
        max_no_progress_continuations = _agy_max_no_progress_continuations()
        initial_submission_signature = final_submission_signature()

        while True:
            # The prompt is the value of `--print`, so it must stay adjacent to
            # the flag and be rebuilt each interrupt cycle.
            tool_call_snapshot = (
                None
                if stream_mode
                else prepare_agy_tool_call_extraction(
                    agy_bin,
                    cwd=workspace_dir,
                )
            )
            print_prompt = _wrap_agy_print_prompt(current_prompt)
            _validate_print_prompt_argv_transport(print_prompt)
            command_args = [*base_args, "--print", print_prompt]
            if timer_context:
                with timer_context:
                    cycle_result = self._run_subprocess(
                        command_args,
                        suppress_output,
                        cwd=workspace_dir,
                        stream_mode=stream_mode,
                        snapshot=tool_call_snapshot,
                    )
                    print()
            else:
                cycle_result = self._run_subprocess(
                    command_args,
                    suppress_output,
                    cwd=workspace_dir,
                    stream_mode=stream_mode,
                    snapshot=tool_call_snapshot,
                )
            content = cycle_result.content
            stderr_content = cycle_result.stderr
            return_code = cycle_result.return_code
            if cycle_result.usage is not None:
                for key in total_usage:
                    total_usage[key] += cycle_result.usage.get(key, 0)

            if self._pending_interrupt_message is not None:
                user_msg = self._pending_interrupt_message
                self._pending_interrupt_message = None
                cycle += 1
                _log_interrupt(user_msg, cycle)
                accumulated_response = _join_response_parts(
                    accumulated_response,
                    content,
                )
                # `agy --print` has no reliable print-mode session persistence,
                # so reconstruct context like the Qwen/OpenCode providers.
                current_prompt = (
                    f"{prompt}\n\n"
                    f"--- Work So Far ---\n{accumulated_response}\n\n"
                    f"--- User Message ---\n{user_msg}\n\n"
                    "Continue working, incorporating the user's message above."
                )
                continue

            if return_code != 0:
                raise subprocess.CalledProcessError(
                    return_code,
                    command_args,
                    output=content,
                    stderr=stderr_content,
                )

            if (
                stream_mode
                and not content.strip()
                and "[agy] result" in (stderr_content or "")
            ):
                raise subprocess.CalledProcessError(
                    return_code,
                    command_args,
                    output=content,
                    stderr=stderr_content,
                )

            if stream_mode:
                structural_progress = cycle_result.progress
            else:
                structural_progress = analyze_agy_turn_progress(tool_call_snapshot)
                append_agy_tool_call_events(tool_call_snapshot)
            is_no_progress, no_progress_reason = _classify_agy_no_progress(
                content,
                structural_progress,
            )
            if is_no_progress:
                # A fresh declaration or durable stage ends the turn through
                # host completion instead of an automatic retry. Check the
                # stage first (a malformed record raises and never prepares
                # a second handoff), then a new submission signature. This
                # runs before the retry budget so a zero or exhausted budget
                # still returns control to the host.
                if _agy_staged_handoff_blocks_continuation():
                    accumulated_response = _join_response_parts(
                        accumulated_response,
                        content,
                    )
                    _log_agy_wait_guard(
                        "staged_handoff_after_no_progress",
                        cycle + no_progress_continuations + 1,
                    )
                    if stream_mode:
                        return InvokeResult(
                            content=accumulated_response,
                            usage=dict(total_usage),
                        )
                    return InvokeResult(content=accumulated_response, usage=None)
                current_signature = final_submission_signature()
                if (
                    current_signature is not None
                    and current_signature != initial_submission_signature
                ):
                    accumulated_response = _join_response_parts(
                        accumulated_response,
                        content,
                    )
                    _log_agy_wait_guard(
                        "accepted_declaration_after_no_progress",
                        cycle + no_progress_continuations + 1,
                    )
                    if stream_mode:
                        return InvokeResult(
                            content=accumulated_response,
                            usage=dict(total_usage),
                        )
                    return InvokeResult(content=accumulated_response, usage=None)
                no_progress_context = _join_response_parts(
                    accumulated_response,
                    content,
                )
                if no_progress_continuations >= max_no_progress_continuations:
                    artifacts_dir = os.environ.get("SASE_ARTIFACTS_DIR")
                    artifact_hint = (
                        f" Artifacts: {artifacts_dir}." if artifacts_dir else ""
                    )
                    raise LLMInvocationError(
                        "Antigravity (`agy`) produced a no-progress print-mode "
                        "reply after "
                        f"{no_progress_continuations} continuation(s); refusing "
                        "to report it as success. Last reason: "
                        f"{no_progress_reason}. This usually means the model is "
                        "waiting on a background task that `agy --print` cannot "
                        f"resume.{artifact_hint}"
                    )
                no_progress_continuations += 1
                current_prompt = _build_no_progress_continuation_prompt(
                    prompt,
                    no_progress_context,
                )
                continue

            accumulated_response = _join_response_parts(accumulated_response, content)
            if stream_mode:
                return InvokeResult(
                    content=accumulated_response, usage=dict(total_usage)
                )
            return InvokeResult(content=accumulated_response, usage=None)
