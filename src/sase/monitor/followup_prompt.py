"""Compose the follow-up agent's prompt after a monitor reaches a terminal state.

Formatting is otherwise pure, so the prompt shape is covered by golden tests
without a real monitor supervisor. The composer may read stored ToolRun triage
(fail-open) to insert a Failure triage section.

The composed prompt is launched as another agent's initial chat message, so
it goes through the same macro/directive expansion as any user-typed
prompt. The routing prefix (``#fork:``, ``%model:``, ``%effort:``) is
deliberately live so the follow-up inherits conversation and model routing.
The rest of the body is enclosed in a disabled macro region so monitor
reason, next-action text, table cells, and output are delivered as literal
data. ``Command``/``Directory`` and retained output still use genuine fences
as defense in depth and to keep persisted prompts readable.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
import json
from typing import Any

from sase.llm_provider.continuation_budget_spans import open_reducible_span_marker
from sase.turns.followup import fork_target_for_settled_starter
from sase.turns.prompt import (
    fenced_block as _fenced_block,
    format_shell_duration as _format_duration,
    turn_routing_prefix,
    untrusted_output_section,
)
from sase.tool.triage_display import followup_triage_lines, load_followup_triage
from sase.macro._disabled_regions import wrap_disabled_region

from .result_projection import (
    DEFAULT_NEXT_OUTPUT,
    NEXT_OUTPUT_CHOICES,
    build_monitor_result_wire,
    command_text_for_monitor_result,
    output_cell_for_selection,
    retained_log_is_truncated,
    retained_log_locator_for_monitor_result,
    retained_log_total_bytes,
    select_monitor_result_evidence,
    selected_raw_limits,
)


def _elapsed_with_budget(elapsed_seconds: float, timeout_seconds: float) -> str:
    elapsed = _format_duration(elapsed_seconds)
    if timeout_seconds > 0:
        return f"{elapsed} of a {_format_duration(timeout_seconds)} budget"
    return elapsed


def _outcome_line(
    monitor_state: str,
    exit_code: int | None,
    elapsed_seconds: float,
    timeout_seconds: float,
    idle_timeout_seconds: float,
    timeout_kind: object,
) -> str:
    if monitor_state == "completed":
        return f"COMPLETED — exit {exit_code if exit_code is not None else 0}"
    if monitor_state == "failed":
        code = exit_code if exit_code is not None else "unknown"
        return f"FAILED — exit {code}"
    if monitor_state == "timeout":
        if timeout_kind in {"idle", "no_progress"}:
            return f"TIMED OUT — no output for {_format_duration(idle_timeout_seconds)}"
        budget = _elapsed_with_budget(elapsed_seconds, timeout_seconds)
        return f"TIMED OUT — did not finish after {budget}"
    return monitor_state.upper()


def _tail_section(output_text: str, tail_lines: int, max_chars: int) -> list[str]:
    rendered = untrusted_output_section(
        f"## Last {tail_lines} lines of output",
        output_text,
        tail_lines,
        max_chars=max_chars,
    )
    heading, *body = rendered
    return [heading, *_reducible_span("old_raw_excerpts", body)]


def _reducible_span(kind: str, body: list[str]) -> list[str]:
    open_marker, close_marker = open_reducible_span_marker(kind=kind)
    return [open_marker, *body, close_marker]


def _routing_prefix(
    starter_name: str | None,
    model: str | None,
    reasoning_effort: str | None,
    next_model: str | None = None,
    agent_session_name: str | None = None,
) -> str:
    fork_target = fork_target_for_settled_starter(
        starter_name=starter_name,
        agent_session_name=agent_session_name,
        settled=starter_name is not None,
        prefer_exact_starter=True,
    )
    return turn_routing_prefix(fork_target, model, reasoning_effort, next_model)


def compose_followup_prompt(
    *,
    starter_name: str | None,
    command: str,
    cwd: str,
    reason: str,
    monitor_state: str,
    exit_code: int | None,
    started_at: str | None,
    stopped_at: str | None,
    elapsed_seconds: float,
    timeout_seconds: float,
    monitor_id: str,
    output_text: str,
    tail_lines: int,
    total_bytes: int,
    output_truncated: bool,
    next_action: str,
    idle_timeout_seconds: float = 0.0,
    timeout_kind: object = None,
    next_output: str = DEFAULT_NEXT_OUTPUT,
    output_log_path: str | None = None,
    model: str | None = None,
    reasoning_effort: str | None = None,
    next_model: str | None = None,
    agent_session_name: str | None = None,
    workspace_degraded_reason: str | None = None,
    diagnostic_manifest: dict[str, object] | None = None,
    retained_log_metadata: dict[str, object] | None = None,
    evidence_selection: dict[str, object] | None = None,
    selected_diagnostics_text: str | None = None,
    starter_execution_id: str | None = None,
    workspace_identity: str | None = None,
    monitor_result: Mapping[str, Any] | None = None,
    checkpoint_ref: str | None = None,
    checkpoint_body: Mapping[str, Any] | None = None,
    tool_run_id: str | None = None,
    triage: Mapping[str, Any] | None = None,
    host_completion_status: str | None = None,
    host_completion_reason: str | None = None,
    host_completion_reasons: Sequence[str] | None = None,
    host_completion_fingerprint_differences: Mapping[str, Any] | None = None,
    host_completion_receipt_path: str | None = None,
    bead_change_notice: str | None = None,
    interrupt_note: str | None = None,
    restart_note: str | None = None,
) -> str:
    """Compose the follow-up agent's full prompt.

    ``starter_name`` set to ``None`` omits the ``#fork:`` prefix -- used when
    the starter did not settle to a terminal marker in time. ``model`` /
    ``reasoning_effort`` (the lane's newest member's routing, inherited onto
    this monitor member) become ``%model:`` / ``%effort:`` prefix directives
    so the follow-up launches with the same routing as the starter; both are
    stripped before the model sees the prompt. A nonempty ``next_model``
    (the ``sase monitor start --model`` selection) replaces that inherited
    pair with a single formatted ``%model:`` expression instead.

    ``next_output`` controls how retained output is projected: ``"auto"``
    (default) uses the outcome-aware Rust selector, ``"tail"`` embeds a
    bounded raw tail, ``"file"`` exposes refs/locators only, and ``"none"``
    leaves only facts plus the ``sase monitor show --all-lines`` pointer.

    ``bead_change_notice`` names the bead changes the session has not read. It
    leads the body, because it may change what the next action should be.
    ``interrupt_note`` follows it when a person stopped the command to deliver
    that change. ``restart_note`` stands there when a restart of the machine cut
    the command off, and then nothing below claims that it finished.
    """
    frozen_result = dict(monitor_result or {})
    if frozen_result:
        monitor_id = _result_text(frozen_result, "monitor_id", monitor_id) or monitor_id
        monitor_state = _monitor_state_from_result(frozen_result, monitor_state)
        exit_code = _result_int(frozen_result, "exit_code", exit_code)
        command = command_text_for_monitor_result(frozen_result, fallback=command)
        cwd = _result_text(frozen_result, "cwd", cwd) or cwd
        started_at = _result_text(frozen_result, "started_at", started_at)
        stopped_at = _result_text(frozen_result, "ended_at", stopped_at)
        elapsed_seconds = _seconds_from_ms(
            frozen_result.get("elapsed_ms"),
            elapsed_seconds,
        )
        timeout_seconds = _seconds_from_ms(
            frozen_result.get("timeout_budget_ms"),
            timeout_seconds,
        )
        timeout_kind = frozen_result.get("timeout_kind") or timeout_kind
        total_bytes = retained_log_total_bytes(frozen_result, fallback=total_bytes)
        output_truncated = retained_log_is_truncated(
            frozen_result,
            fallback=output_truncated,
        )
        output_log_path = retained_log_locator_for_monitor_result(
            frozen_result,
            fallback=output_log_path,
        )
        retained = frozen_result.get("retained_log")
        if isinstance(retained, Mapping):
            retained_log_metadata = dict(retained)

    log_pointer = f"sase monitor show {monitor_id} --all-lines"
    diagnostic_ref = (
        diagnostic_manifest.get("manifest_ref") if diagnostic_manifest else None
    )
    retained_log = dict(retained_log_metadata or {})
    if not retained_log:
        retained_log = {
            "log_ref": f"file:monitor-retained-log:{monitor_id}",
            "local_locator": output_log_path,
            "total_observed_bytes": total_bytes,
            "complete": not output_truncated,
            "drain_confirmed": True,
        }
    result = (
        frozen_result
        if frozen_result
        else build_monitor_result_wire(
            monitor_id=monitor_id,
            monitor_state=monitor_state,
            exit_code=exit_code,
            command=command,
            cwd=cwd,
            started_at=started_at,
            stopped_at=stopped_at,
            elapsed_seconds=elapsed_seconds,
            timeout_seconds=timeout_seconds,
            timeout_kind=timeout_kind,
            starter_execution_id=starter_execution_id
            or starter_name
            or agent_session_name,
            workspace_identity=workspace_identity or cwd,
            diagnostic_manifest_ref=diagnostic_ref,
            retained_log=retained_log,
        )
    )
    selection = evidence_selection or select_monitor_result_evidence(
        result,
        next_output=next_output,
        diagnostic_manifest=diagnostic_manifest,
    )
    rows = [
        (
            "Outcome",
            "UNKNOWN — the machine restarted"
            if restart_note
            else _outcome_line(
                monitor_state,
                exit_code,
                elapsed_seconds,
                timeout_seconds,
                idle_timeout_seconds,
                timeout_kind,
            ),
        ),
        ("Started", started_at or "unknown"),
        # A settlement after the restart cannot know when the command ended.
        ("Finished", "unknown" if restart_note else stopped_at or "unknown"),
        (
            "Elapsed",
            "unknown"
            if restart_note
            else _elapsed_with_budget(elapsed_seconds, timeout_seconds),
        ),
        (
            "Output",
            output_cell_for_selection(
                total_bytes=total_bytes,
                output_truncated=output_truncated,
                selection=selection,
                log_pointer=log_pointer,
                output_log_path=output_log_path,
            ),
        ),
    ]
    if tool_run_id:
        rows.append(("Tool run", f"sase tool show {tool_run_id}"))
    table = "\n".join(f"| **{label}** | {value} |" for label, value in rows)

    sections = [
        *(
            _fenced_block("Your bead changed while you waited", bead_change_notice)
            if bead_change_notice
            else []
        ),
        _heading(
            restarted=restart_note is not None,
            interrupted=interrupt_note is not None and monitor_state == "stopped",
        ),
        "",
        *([restart_note, ""] if restart_note else []),
        *([interrupt_note, ""] if interrupt_note else []),
        *_fenced_block("Command", command),
        *_fenced_block("Directory", cwd),
        "| | |",
        "| --- | --- |",
        table,
        "",
        f"**Why this was monitored:** {reason}",
        "",
    ]
    raw_limits = selected_raw_limits(selection, requested_tail_lines=tail_lines)
    triage_section = _failure_triage_section(
        triage=triage,
        tool_run_id=tool_run_id,
        monitor_id=monitor_id,
        exit_code=exit_code,
    )
    if triage_section:
        sections.extend(triage_section)
    if selected_diagnostics_text and selection.get("diagnostic_stage_ids"):
        sections.extend(
            [
                "## Selected diagnostics",
                "",
                *_reducible_span(
                    "newest_diagnostics",
                    _fenced_block(
                        "Diagnostics (untrusted program output)",
                        selected_diagnostics_text,
                    ),
                ),
                "",
            ]
        )
    if raw_limits is not None:
        selected_tail_lines, max_chars = raw_limits
        sections.extend(_tail_section(output_text, selected_tail_lines, max_chars))
    if workspace_degraded_reason:
        sections.extend(
            [
                "## Follow-up workspace",
                "",
                workspace_degraded_reason,
                "",
            ]
        )
    if checkpoint_ref or checkpoint_body:
        sections.extend(_checkpoint_section(checkpoint_ref, checkpoint_body))
    host_completion_section = _host_completion_section(
        host_completion_status=host_completion_status,
        host_completion_reason=host_completion_reason,
        host_completion_reasons=host_completion_reasons,
        host_completion_fingerprint_differences=(
            host_completion_fingerprint_differences
        ),
        host_completion_receipt_path=host_completion_receipt_path,
        monitor_state=monitor_state,
        exit_code=exit_code,
        elapsed_seconds=elapsed_seconds,
        timeout_seconds=timeout_seconds,
        idle_timeout_seconds=idle_timeout_seconds,
        timeout_kind=timeout_kind,
    )
    if host_completion_section:
        sections.extend(host_completion_section)
    sections.extend(
        [
            "## Your next action",
            "",
            next_action,
        ]
    )
    body = wrap_disabled_region("\n".join(sections))
    prefix = _routing_prefix(
        starter_name,
        model,
        reasoning_effort,
        next_model,
        agent_session_name=agent_session_name,
    )
    return f"{prefix}\n{body}" if prefix else body


def _heading(*, restarted: bool, interrupted: bool) -> str:
    if restarted:
        return "# Monitored command was cut off by a restart"
    if interrupted:
        return "# Monitored command stopped early"
    return "# Monitored command finished"


def _host_completion_reason_gloss(reason: str) -> str | None:
    """Return the one-line gloss for a host-completion recovery reason."""
    if reason.startswith(("missing_required_stage:", "skipped_required_stage:")):
        stage = reason.split(":", 1)[1] or reason
        return (
            f"the check produced no matching stage evidence for '{stage}' — "
            "re-running the same check cannot fix this; run the verification "
            "inline, then `sase final submit` the same wrapper file."
        )
    if reason.startswith("contradictory_stage:"):
        stage = reason.split(":", 1)[1] or reason
        return (
            f"the '{stage}' stage contradicted the overall pass — inspect its "
            "diagnostics instead of re-running the same check."
        )
    if reason.startswith("stage_error:"):
        stage = reason.split(":", 1)[1] or reason
        return (
            f"the '{stage}' stage errored — inspect its diagnostics instead of "
            "re-running the same check."
        )
    if reason.startswith("unknown_required_stage:"):
        stage = reason.split(":", 1)[1] or reason
        return (
            f"the '{stage}' stage reported an unknown status — inspect its "
            "diagnostics instead of re-running the same check."
        )
    if reason == "stale_worktree_fingerprint":
        return (
            "the sealed and current repository observations differ. The cause may "
            "be a worktree value, ownership metadata, or repository discovery "
            "change; inspect the recorded components before deciding whether to "
            "re-prepare. A genuinely changed tree still requires fresh verification."
        )
    if reason == "changed_finalizer_requirements":
        return "the finalizer plan changed after sealing — re-prepare the completion."
    if reason.startswith("new_repository_obligation:"):
        return (
            "a new repository obligation appeared after sealing — re-prepare "
            "with the current obligations."
        )
    if reason.startswith("unsupported_executor:"):
        return (
            "the plan needs a provider host completion cannot run — finish the "
            "change by hand."
        )
    if reason == "unread_bead_changes":
        return (
            "someone changed the bead and no agent has read it — read the bead and "
            "do any work the change needs. If you change no files, the check above "
            "still stands: run `sase final submit` instead of the same check again."
        )
    if reason == "incomplete_observations":
        return (
            "some repository observations were incomplete — re-observe and re-prepare."
        )
    if reason == "unknown_head":
        return (
            "a repository HEAD could not be determined — resolve the checkout, "
            "then re-prepare."
        )
    return None


def _host_completion_section(
    *,
    host_completion_status: str | None,
    host_completion_reason: str | None,
    host_completion_reasons: Sequence[str] | None,
    host_completion_fingerprint_differences: Mapping[str, Any] | None,
    host_completion_receipt_path: str | None,
    monitor_state: str,
    exit_code: int | None,
    elapsed_seconds: float,
    timeout_seconds: float,
    idle_timeout_seconds: float,
    timeout_kind: object,
) -> list[str]:
    """Render the recovery reason section for a recovered host completion."""
    if host_completion_status != "recovery":
        return []
    reasons = [str(item) for item in (host_completion_reasons or []) if str(item)]
    if not reasons and host_completion_reason:
        reasons = [host_completion_reason]
    if not reasons:
        return []
    outcome = _outcome_line(
        monitor_state,
        exit_code,
        elapsed_seconds,
        timeout_seconds,
        idle_timeout_seconds,
        timeout_kind,
    )
    lines = [
        "## Host completion",
        "",
        f"Verification {outcome}, but host completion did not land the change.",
        "",
    ]
    for code in reasons:
        gloss = _host_completion_reason_gloss(code)
        if gloss:
            lines.append(f"- `{code}` — {gloss}")
        else:
            lines.append(f"- `{code}`")
    if "stale_worktree_fingerprint" in reasons:
        lines.extend(
            _fingerprint_difference_lines(
                host_completion_fingerprint_differences,
                host_completion_receipt_path,
            )
        )
    lines.append("")
    return lines


def _fingerprint_difference_lines(
    differences: Mapping[str, Any] | None,
    receipt_path: str | None,
) -> list[str]:
    """Render bounded comparison evidence without guessing at older records."""
    if not isinstance(differences, Mapping):
        return [
            "",
            "The host-completion receipt did not record component evidence, so "
            "the specific difference is unknown. Do not assume the worktree "
            "changed; inspect repository ownership and discovery state.",
        ]

    raw_items = differences.get("items")
    items = (
        [item for item in raw_items if isinstance(item, Mapping)]
        if isinstance(raw_items, Sequence) and not isinstance(raw_items, str | bytes)
        else []
    )
    total = _nonnegative_int(differences.get("total_count"), len(items))
    omitted = _nonnegative_int(
        differences.get("omitted_count"), max(0, total - len(items))
    )
    if not items:
        return [
            "",
            "The evaluator recorded no component-level explanation for this "
            "fingerprint refusal.",
            *_fingerprint_receipt_pointer(receipt_path),
        ]

    visible = [_bounded_fingerprint_item(item) for item in items[:24]]
    values_truncated = any(
        value.endswith("…")
        for item in visible
        for value in item.values()
        if isinstance(value, str)
    )
    payload: dict[str, Any]
    while True:
        payload = {
            "total_count": total,
            "omitted_count": max(omitted, total - len(visible)),
            "items": visible,
        }
        if values_truncated:
            payload["values_truncated"] = True
        encoded = json.dumps(
            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
        )
        if len(encoded) <= 6000 or not visible:
            break
        visible.pop()
    lines = [
        "",
        "Recorded fingerprint differences (repository IDs, hashes, and paths):",
    ]
    lines.extend(_fenced_block("Fingerprint comparison JSON", encoded))
    if payload["omitted_count"] or values_truncated:
        lines.extend(
            [
                "Some component detail is omitted from this prompt. Full retained "
                "diagnostic data is in the monitor host-completion receipt.",
                *_fingerprint_receipt_pointer(receipt_path),
            ]
        )
    return lines


def _bounded_fingerprint_item(item: Mapping[str, Any]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key in (
        "repo_id",
        "repo_name",
        "repo_kind",
        "component",
        "path",
        "expected",
        "observed",
    ):
        value = item.get(key)
        if isinstance(value, str) and len(value) > 256:
            result[key] = value[:255] + "…"
        elif value is not None:
            result[key] = value
    return result


def _fingerprint_receipt_pointer(receipt_path: str | None) -> list[str]:
    if not receipt_path:
        return []
    return [f"Receipt: `{receipt_path}`."]


def _nonnegative_int(value: object, fallback: int) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return max(0, fallback)


def _failure_triage_section(
    *,
    triage: Mapping[str, Any] | None,
    tool_run_id: str | None,
    monitor_id: str,
    exit_code: int | None,
) -> list[str]:
    """Insert stored triage before selected diagnostics when available."""
    payload: dict[str, Any] | None
    if isinstance(triage, Mapping):
        payload = dict(triage)
    else:
        payload = load_followup_triage(
            tool_run_id=tool_run_id, monitor_id=monitor_id or None
        )
    if not payload:
        return []
    run_id = str(payload.get("run_id") or tool_run_id or "")
    if not run_id:
        return []
    return followup_triage_lines(payload, run_id=run_id, exit_code=exit_code)


def _checkpoint_section(
    checkpoint_ref: str | None,
    checkpoint_body: Mapping[str, Any] | None,
) -> list[str]:
    rows = ["## Continuation checkpoint", ""]
    if checkpoint_ref:
        rows.extend([f"- **Ref:** `{checkpoint_ref}`", ""])
    if checkpoint_body:
        rows.extend(
            [
                *_fenced_block(
                    "Checkpoint (JSON)",
                    json.dumps(
                        checkpoint_body,
                        ensure_ascii=False,
                        indent=2,
                        sort_keys=True,
                    ),
                ),
                "",
            ]
        )
    else:
        rows.extend(["_Checkpoint body was unavailable from the frozen ref._", ""])
    return rows


def _monitor_state_from_result(
    result: Mapping[str, Any],
    fallback: str,
) -> str:
    outcome = result.get("outcome")
    return outcome if isinstance(outcome, str) and outcome else fallback


def _result_text(
    result: Mapping[str, Any],
    key: str,
    fallback: str | None,
) -> str | None:
    value = result.get(key)
    return value if isinstance(value, str) and value else fallback


def _result_int(
    result: Mapping[str, Any],
    key: str,
    fallback: int | None,
) -> int | None:
    value = result.get(key)
    return value if isinstance(value, int) and not isinstance(value, bool) else fallback


def _seconds_from_ms(value: object, fallback: float) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return fallback
    return max(0.0, float(value) / 1000.0)


__all__ = ["DEFAULT_NEXT_OUTPUT", "NEXT_OUTPUT_CHOICES", "compose_followup_prompt"]
