"""Post-execution finalization helpers for ``run_agent_runner``.

Contains the bookkeeping that runs after the agent's execution loop:
exec-outcome classification, error done.json writing, telemetry run
metrics + structured run log, and the user-completion notification.
"""

import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

from sase.agent.bead_cancel import CANCELED_START_OUTCOME
from sase.axe.image_attachments import (
    MAX_COMPLETION_IMAGE_ATTACHMENTS,
    append_unique_paths,
)
from sase.axe.recorded_turn_model import read_recorded_turn_model
from sase.axe.run_agent_helpers import read_commit_result_metadata
from sase.axe.run_agent_phases import build_done_marker, record_stop_time
from sase.axe.run_agent_repeat_stop import STOP_OUTPUT_VARIABLE
from sase.bead.epic_launch_handoff import CompletionNotificationPayload
from sase.core.agent_artifact_index_lifecycle import (
    update_agent_artifact_index_for_marker_mutation,
)
from sase.core.atomic_json import write_json_marker_atomic
from sase.core.agent_output_variables import read_agent_output_variables
from sase.core.dismissed_agent_completion import SHELL_HANDOFF_OUTCOMES
from sase.core.output_variable_values import VarValue
from sase.telemetry.metrics import (
    AGENT_ACTIVE,
    AGENT_RUN_DURATION,
    AGENT_RUNS,
)
from sase.plan_chain import (
    agent_session_value,
)


_COMPLETION_NOTIFICATION_SUPPRESSED_OUTCOMES = (
    frozenset({"plan_rejected", CANCELED_START_OUTCOME}) | SHELL_HANDOFF_OUTCOMES
)
_MAX_ERROR_SUMMARY_NOTE_BYTES = 4 * 1024


def classify_exec_success(*, success: bool, outcome: str) -> bool:
    """Map execution-loop outcomes to runner success semantics.

    Plan-rejected and epic-approved runs, and runs whose bead was canceled, are
    terminal user decisions rather than runner failures.
    """
    return success or outcome in {
        "plan_rejected",
        "epic_approved",
        CANCELED_START_OUTCOME,
    }


def write_error_done_marker(
    *,
    current_artifacts_dir: str,
    cl_name: str,
    project_file: str,
    timestamp: str,
    artifacts_timestamp: str,
    workspace_num: int,
    workspace_dir: str,
    output_path: str,
    agent_name: str | None,
    agent_model: str | None,
    agent_llm_provider: str | None,
    agent_vcs_provider: str | None,
    agent_hidden: bool,
    error: str,
    traceback_str: str,
    failure_facts: dict[str, Any] | None = None,
    recovery: dict[str, Any] | None = None,
) -> None:
    """Write a failed ``done.json`` so the TUI can display the error.

    Best-effort: swallows write failures so an exception in the error
    handler doesn't mask the original error.
    """
    try:
        exec_llm_provider: str | None = None
        try:
            meta_path = os.path.join(current_artifacts_dir, "agent_meta.json")
            with open(meta_path, encoding="utf-8") as f:
                meta = json.load(f)
            value = meta.get("exec_llm_provider")
            if isinstance(value, str) and value:
                exec_llm_provider = value
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            pass
        error_done = build_done_marker(
            cl_name,
            project_file,
            timestamp,
            artifacts_timestamp,
            workspace_num,
            workspace_dir,
            output_path,
            "failed",
            agent_name=agent_name,
            agent_model=agent_model,
            agent_llm_provider=agent_llm_provider,
            agent_exec_llm_provider=exec_llm_provider,
            agent_vcs_provider=agent_vcs_provider,
            agent_hidden=agent_hidden,
            error=error,
            traceback_str=traceback_str,
            failure_facts=failure_facts,
            recovery=recovery,
        )
        write_json_marker_atomic(Path(current_artifacts_dir) / "done.json", error_done)
        update_agent_artifact_index_for_marker_mutation(current_artifacts_dir)
    except Exception as exc:
        print(
            f"Error writing failed done.json under {current_artifacts_dir}: {exc}",
            file=sys.stderr,
        )


def record_completion_metrics(
    *,
    success: bool,
    duration_seconds: float,
    agent_llm_provider: str | None,
    agent_model: str | None,
    workflow_name: str,
    project_name: str,
    cl_name: str,
    workspace_num: int,
    artifacts_dir: str,
    current_artifacts_dir: str,
    prompt: str,
    active_agent_started: bool = True,
    completion_time: datetime | None = None,
) -> None:
    """Record run metrics, stop time, and the structured run log."""
    provider = agent_llm_provider or ""
    AGENT_RUNS.labels(
        llm_provider=provider,
        status="ok" if success else "error",
        workflow=workflow_name,
    ).inc()
    AGENT_RUN_DURATION.labels(llm_provider=provider, workflow=workflow_name).observe(
        duration_seconds
    )
    if active_agent_started:
        AGENT_ACTIVE.labels(llm_provider=provider, project=project_name).dec()

    record_stop_time(artifacts_dir, current_artifacts_dir, stopped_at=completion_time)

    try:
        from sase.logs.run_log import log_agent_run

        log_agent_run(
            workflow=workflow_name,
            project=project_name,
            branch_or_workspace=cl_name,
            workspace_num=workspace_num,
            model=agent_model,
            llm_provider=agent_llm_provider,
            duration_seconds=duration_seconds,
            status="success" if success else "failed",
            artifacts_dir=current_artifacts_dir,
            prompt_preview=prompt[:100] if prompt else None,
        )
    except Exception:
        pass


def _completion_explicit_artifact_paths(
    current_artifacts_dir: str | None,
    *,
    existing_paths: list[str],
) -> list[str]:
    """Return explicit artifact file paths for notification attachment."""
    if not current_artifacts_dir:
        return []

    try:
        from sase.core.artifact_file_facade import list_explicit_artifact_files
        from sase.core.continuation_retention import CONTINUATION_PORTABLE_LABEL_PREFIX

        artifacts = list_explicit_artifact_files(current_artifacts_dir)
    except Exception:
        return []

    existing_keys = {
        os.path.abspath(os.path.expanduser(path)) for path in existing_paths if path
    }
    paths: list[str] = []
    for artifact in artifacts:
        label = str(getattr(artifact, "label", "") or "")
        if label.startswith(CONTINUATION_PORTABLE_LABEL_PREFIX):
            continue
        source_path = getattr(artifact, "source_path", None)
        if source_path:
            try:
                source_key = os.path.abspath(os.path.expanduser(source_path))
            except (OSError, TypeError, ValueError):
                source_key = None
            if source_key in existing_keys:
                continue
        path = artifact.path
        if not path:
            continue
        try:
            if os.path.isfile(path):
                paths.append(path)
        except (OSError, ValueError):
            continue
    return paths


def _completion_output_variables(
    current_artifacts_dir: str | None,
) -> dict[str, VarValue]:
    """Return user-facing output variables for completion notifications."""
    if not current_artifacts_dir:
        return {}

    try:
        variables = read_agent_output_variables(current_artifacts_dir)
    except Exception:
        return {}

    return {
        key: variables[key] for key in sorted(variables) if key != STOP_OUTPUT_VARIABLE
    }


def _held_staged_handoff_note(current_artifacts_dir: str | None) -> str | None:
    """Name a held staged handoff for failure notifications, if any.

    A refused adoption ends the run as failed; the completion note must name
    the held kind, staged ID, and concrete reason so the user can re-adopt.
    """
    if not current_artifacts_dir:
        return None
    from sase.axe.staged_handoff_notifications import (
        held_staged_handoff_notification,
    )

    notice = held_staged_handoff_notification(
        current_artifacts_dir, include_malformed_receipt=True
    )
    return notice.note if notice is not None else None


def _sdd_publication_error(current_artifacts_dir: str | None) -> str | None:
    """Read the planner's recorded SDD publication failure, if any.

    Set by the accepted-plan path when a host-owned epic launch survived a
    failure to publish the planner's own SDD artifacts.
    """
    if not current_artifacts_dir:
        return None
    meta_path = os.path.join(current_artifacts_dir, "agent_meta.json")
    try:
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    value = meta.get("sdd_publication_error") if isinstance(meta, dict) else None
    return value if isinstance(value, str) and value else None


def _deferred_commit_notes(current_artifacts_dir: str | None) -> list[str]:
    """Describe every commit deferral the host upheld this turn, if any."""
    if not current_artifacts_dir:
        return []
    from sase.axe.runner_reporting import deferred_commit_details

    notes = []
    for item in deferred_commit_details(current_artifacts_dir):
        reason = item.get("reason") or "unknown"
        paths = item.get("paths")
        path_text = (
            ", ".join(str(path) for path in paths)
            if isinstance(paths, list) and paths
            else "no paths"
        )
        notes.append(
            f"This turn deferred a commit ({reason}): {path_text}. The tree is "
            "left dirty on purpose; inspect it and run `sase stitch create` "
            "from the repository to finish the commit by hand."
        )
    return notes


def _completion_notification_agent_name(
    agent_name: str | None,
    current_artifacts_dir: str | None,
) -> str | None:
    """Prefer the artifact's agent session for user-facing completion identity.

    Monitor follow-up shells such as ``0bw--1`` belong to agent session ``0bw``.
    The completion note, ``action_data.agent_name``, and bead-display lookup
    should name that agent session. Missing or malformed metadata keeps
    *agent_name*; the agent session is never inferred from dotted standalone
    names such as ``sase-x.3``.
    """
    if not current_artifacts_dir:
        return agent_name
    meta_path = os.path.join(current_artifacts_dir, "agent_meta.json")
    try:
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return agent_name
    agent_session = agent_session_value(meta) if isinstance(meta, dict) else None
    if isinstance(agent_session, str):
        agent_session = agent_session.strip()
        if agent_session:
            return agent_session
    return agent_name


def _commit_message_for_notification(
    step_output: dict[str, Any] | None, current_artifacts_dir: str | None
) -> str | None:
    step_message = (step_output or {}).get("meta_commit_message")
    if not isinstance(step_message, str) or not step_message:
        step_message = None

    commit_message = read_commit_result_metadata(current_artifacts_dir).get(
        "meta_commit_message"
    )
    return commit_message or step_message


def _completion_prompt_action_data(
    current_artifacts_dir: str | None, prompt: str
) -> dict[str, str]:
    """Prefer the durable prompt file over duplicating its contents in a row."""
    if current_artifacts_dir:
        from sase.legacy_xprompt_names import resolve_raw_prompt_path

        path = resolve_raw_prompt_path(Path(current_artifacts_dir))
        if path is not None:
            try:
                if path.read_text(encoding="utf-8") == prompt:
                    return {"prompt_path": str(path)}
            except OSError:
                pass
    return {"prompt": prompt}


def _completion_error_summary_note(
    summary: str,
    *,
    error_report_path: str | None,
    output_path: str,
) -> str:
    """Bound the inline failure note and point to its complete report."""
    summary_bytes = summary.encode("utf-8")
    if len(summary_bytes) <= _MAX_ERROR_SUMMARY_NOTE_BYTES:
        return summary

    if error_report_path:
        pointer = f"\n\nFull error report: {error_report_path}"
    elif Path(output_path).is_file():
        pointer = f"\n\nFull run output: {output_path}"
    else:
        pointer = "\n\nError summary truncated."
    budget = max(0, _MAX_ERROR_SUMMARY_NOTE_BYTES - len(pointer.encode("utf-8")))
    prefix = summary_bytes[:budget].decode("utf-8", errors="ignore")
    return prefix + pointer


def send_completion_notification(
    *,
    cl_name: str,
    artifacts_timestamp: str,
    workflow_name: str,
    success: bool,
    agent_hidden: bool,
    agent_name: str | None,
    agent_model: str | None,
    agent_llm_provider: str | None,
    error_summary: str | None,
    error_report_path: str | None,
    saved_path: str | None,
    diff_path: str | None,
    current_artifacts_dir: str | None = None,
    markdown_pdf_paths: list[str] | None = None,
    markdown_source_count: int | None = None,
    image_paths: list[str] | None = None,
    video_paths: list[str] | None = None,
    output_path: str,
    step_output: dict[str, Any] | None,
    prompt: str,
    outcome: str | None = None,
    runtime: str | None = None,
    held_workspace_num: int | None = None,
    held_workspace_dir: str | None = None,
) -> None:
    from sase.attachments.markdown_pdf import MAX_MARKDOWN_PDF_ATTACHMENTS
    from sase.agent.bead_display import format_agent_bead_display_for_name
    from sase.llm_provider.registry import format_provider_model_label

    if outcome in _COMPLETION_NOTIFICATION_SUPPRESSED_OUTCOMES:
        return

    extra_files = [p for p in [saved_path, diff_path] if p]

    # For failures: attach error report (first) and output log
    if not success:
        if error_report_path:
            extra_files.insert(0, error_report_path)
        if os.path.isfile(output_path):
            extra_files.append(output_path)
    extra_files.extend(append_unique_paths(markdown_pdf_paths or [], extra_files))
    image_candidates = append_unique_paths(image_paths or [], extra_files)
    image_attachment_count = len(image_candidates)
    if image_attachment_count <= MAX_COMPLETION_IMAGE_ATTACHMENTS:
        extra_files.extend(image_candidates)
    extra_files.extend(append_unique_paths(video_paths or [], extra_files))
    explicit_artifact_paths = _completion_explicit_artifact_paths(
        current_artifacts_dir,
        existing_paths=extra_files,
    )
    extra_files.extend(append_unique_paths(explicit_artifact_paths, extra_files))

    retention_record = None
    if current_artifacts_dir:
        from sase.workspace_provider.retention_record import (
            read_workspace_retention_record,
        )

        retention_record = read_workspace_retention_record(current_artifacts_dir)
    if retention_record is not None and retention_record.unresolved:
        extra_files.extend(
            append_unique_paths(
                [retention_record.path, *retention_record.snapshot_paths], extra_files
            )
        )

    turn_model = read_recorded_turn_model(
        current_artifacts_dir,
        fallback_model=agent_model,
        fallback_llm_provider=agent_llm_provider,
    )
    agent_label = format_provider_model_label(turn_model.llm_provider, turn_model.model)
    display_agent_name = _completion_notification_agent_name(
        agent_name, current_artifacts_dir
    )

    # Build notes — include error summary for failures
    name_part = f" @{display_agent_name}" if display_agent_name else ""
    notes = [
        f"{agent_label}{name_part} {'completed' if success else 'failed'}: {workflow_name}"
    ]
    if retention_record is not None and retention_record.unresolved:
        from sase.workspace_provider.retention_record import (
            configured_held_claim_ttl_days,
            workspace_retention_lines,
        )

        notes.extend(
            workspace_retention_lines(
                retention_record,
                held_claim_ttl_days=configured_held_claim_ttl_days(),
            )
        )
    if not success and error_summary:
        notes.append(
            _completion_error_summary_note(
                error_summary,
                error_report_path=error_report_path,
                output_path=output_path,
            )
        )
    if not success:
        from sase.axe.staged_handoff_notifications import saved_swap_explanation

        explanation = (
            saved_swap_explanation(current_artifacts_dir)
            if current_artifacts_dir
            else None
        )
        if explanation:
            notes.append(explanation)
        held_staged_note = _held_staged_handoff_note(current_artifacts_dir)
        if held_staged_note:
            notes.append(held_staged_note)
    sdd_publication_error = _sdd_publication_error(current_artifacts_dir)
    if sdd_publication_error:
        notes.append(
            "The planner's SDD publication failed, so its prompt archive entry "
            f"is missing ({sdd_publication_error}); the host-owned epic launch "
            "is unaffected."
        )
    if success:
        notes.extend(_deferred_commit_notes(current_artifacts_dir))
    if held_workspace_num is not None:
        location = held_workspace_dir or f"workspace #{held_workspace_num}"
        if retention_record is None or not retention_record.unresolved:
            notes.append(
                f"Workspace #{held_workspace_num} is held at {location}. Inspect or "
                "commit its changes, then dismiss this agent to release it."
            )
    if (
        markdown_source_count is not None
        and markdown_source_count > MAX_MARKDOWN_PDF_ATTACHMENTS
    ):
        notes.append(
            f"Edited {markdown_source_count} Markdown files; skipped PDF attachments "
            f"because the limit is {MAX_MARKDOWN_PDF_ATTACHMENTS}."
        )
    if image_attachment_count > MAX_COMPLETION_IMAGE_ATTACHMENTS:
        notes.append(
            f"Discovered {image_attachment_count} images; skipped image attachments "
            f"because the limit is {MAX_COMPLETION_IMAGE_ATTACHMENTS}."
        )

    # For failures with an error report, use ViewErrorReport action
    # so <enter> opens the report in $EDITOR. Otherwise JumpToAgent.
    commit_message = _commit_message_for_notification(
        step_output, current_artifacts_dir
    )
    pr_url = (step_output or {}).get("meta_pr_url")
    bead_display = format_agent_bead_display_for_name(
        display_agent_name, include_description=True
    )
    runtime_data = {"runtime": runtime} if runtime else {}
    output_variables = _completion_output_variables(current_artifacts_dir)
    output_variables_data = (
        {
            "output_variables": json.dumps(
                output_variables,
                ensure_ascii=False,
                sort_keys=True,
            )
        }
        if output_variables
        else {}
    )

    action: str
    action_data: dict[str, str]
    if not success and error_report_path:
        action = "ViewErrorReport"
        action_data = {
            "error_report_path": error_report_path,
            "patch_name": cl_name,
            "cl_name": cl_name,
            "raw_suffix": artifacts_timestamp,
            **({"agent_name": display_agent_name} if display_agent_name else {}),
            **({"bead_display": bead_display} if bead_display else {}),
            **turn_model.action_data(),
            **({"commit_message": commit_message} if commit_message else {}),
            **({"pr_url": pr_url} if pr_url else {}),
            **runtime_data,
            **output_variables_data,
        }
    else:
        action = "JumpToAgent"
        action_data = {
            "patch_name": cl_name,
            "cl_name": cl_name,
            "raw_suffix": artifacts_timestamp,
            **({"agent_name": display_agent_name} if display_agent_name else {}),
            **({"bead_display": bead_display} if bead_display else {}),
            **turn_model.action_data(),
            **_completion_prompt_action_data(current_artifacts_dir, prompt),
            **({"commit_message": commit_message} if commit_message else {}),
            **({"pr_url": pr_url} if pr_url else {}),
            **runtime_data,
            **output_variables_data,
        }

    payload = CompletionNotificationPayload(
        sender="user-agent",
        cl_name=cl_name,
        success=success,
        notes=notes,
        action=action,
        action_data=action_data,
        extra_files=extra_files,
        silent=agent_hidden,
        tags=["done"] if success and action == "JumpToAgent" else None,
    )
    if outcome == "epic_approved":
        from sase.bead.epic_launch_handoff import defer_epic_completion

        if defer_epic_completion(current_artifacts_dir, payload):
            return

    from sase.bead.epic_launch_handoff import send_completion_payload

    send_completion_payload(payload)
