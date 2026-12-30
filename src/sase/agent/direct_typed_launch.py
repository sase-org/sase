"""Direct user-initiated typed launches from sase's TUI and ``sase run``.

A direct submission is already authorized. This module writes a durable
bundle the admission coordinator can reopen, then dispatches through
``dispatch_typed_launch_request`` without a LaunchApproval gate.
"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

if TYPE_CHECKING:
    from sase.history.prompt_store import PromptOrigin

from sase.agent.launch_project_scope import launch_notices, launch_project_scope
from sase.agent.launch_admission_store import UNITS_DIRNAME, admission_dir, read_json
from sase.agent.launch_request_planning import (
    expand_prompt_for_typed_launch,
    prepare_typed_launch_plan,
    resolve_typed_launch_selected_project,
    typed_launch_project_display_name,
)
from sase.agent.launch_request_types import (
    DIRECT_TYPED_LAUNCH_KIND,
    ApprovedLaunchDispatchResult,
    LaunchRequestError,
)
from sase.core.atomic_json import write_json_marker_atomic
from sase.core import paths
from sase.notification_gates.paths import REQUEST_FILENAME

_TYPED_LAUNCHES_SUBDIR = "typed_launches"


def typed_launches_dir() -> Path:
    """Return the directory that holds every direct typed-launch bundle."""
    return paths.sase_subdir(_TYPED_LAUNCHES_SUBDIR)


def typed_launch_bundle_dir(request_id: str) -> Path:
    """Return the durable bundle directory for one stable request identity."""
    return typed_launches_dir() / request_id


def _write_direct_typed_launch_bundle(
    *,
    prompt: str,
    expanded_prompt: str,
    typed_plan: Mapping[str, Any],
    source_cwd: str,
    source_surface: str,
    selected_project: str | None,
    project_file: str | None = None,
    safe_inputs: Mapping[str, Any] | None = None,
    unit_dispatch_metadata: Mapping[str, Any] | None = None,
    request_id: str | None = None,
    launch_submitted_at: str | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Atomically persist a coordinator-readable direct typed-launch bundle."""
    digest = str(typed_plan.get("content_digest") or "")
    if not digest:
        raise LaunchRequestError(
            "invalid_request",
            "typed_plan",
            "typed launch plan is missing content_digest",
        )
    request_id = request_id or f"launch-{uuid4()}"
    if launch_submitted_at is None:
        from sase.agent.launch_submission import capture_launch_submitted_at

        launch_submitted_at = capture_launch_submitted_at()
    payload: dict[str, Any] = {
        "request_id": request_id,
        "source_surface": source_surface,
        "typed_plan": dict(typed_plan),
        "plan_digest": digest,
        "plan_schema_version": typed_plan.get("schema_version"),
        "dispatch": {"cwd": source_cwd, "prompt": prompt},
        "submitted_prompt": prompt,
        "expanded_prompt": expanded_prompt,
        "safe_inputs": dict(safe_inputs or {}),
        "launch_submitted_at": launch_submitted_at,
    }
    if unit_dispatch_metadata:
        payload["unit_dispatch_metadata"] = dict(unit_dispatch_metadata)
    if selected_project:
        payload["selected_project"] = selected_project
        display = typed_launch_project_display_name(selected_project)
        if display:
            payload["selected_project_display"] = display
    if project_file:
        payload["project_file"] = project_file
    envelope: dict[str, object] = {
        "kind": DIRECT_TYPED_LAUNCH_KIND,
        "request_id": request_id,
        "payload": payload,
    }
    bundle_dir = typed_launch_bundle_dir(request_id)
    bundle_dir.mkdir(parents=True, exist_ok=True)
    lock_path = bundle_dir / ".request.lock"
    with lock_path.open("a+", encoding="utf-8") as lock_file:
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        request_path = bundle_dir / REQUEST_FILENAME
        if request_path.exists():
            from sase.agent.launch_request_response import read_launch_request
            from sase.agent.launch_admission_request_data import (
                typed_plan_from_request,
            )

            existing = read_launch_request(bundle_dir)
            existing_digest = str(existing.get("plan_digest") or "")
            try:
                existing_plan_digest = typed_plan_from_request(existing).content_digest
            except Exception as exc:
                raise LaunchRequestError(
                    "invalid_request",
                    str(request_path),
                    f"existing typed launch bundle is invalid: {exc}",
                ) from exc
            if (
                str(existing.get("request_id") or "") != request_id
                or str(existing.get("source_surface") or "") != source_surface
                or existing_digest != digest
                or existing_plan_digest != digest
            ):
                raise LaunchRequestError(
                    "invalid_request",
                    str(request_path),
                    "an existing typed launch bundle has a different identity or plan digest",
                )
            return bundle_dir, existing
        write_json_marker_atomic(request_path, envelope)
        fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
    return bundle_dir, payload


def write_typed_launch_bundle(
    *,
    prompt: str,
    expanded_prompt: str,
    typed_plan: Mapping[str, Any],
    source_cwd: str,
    source_surface: str,
    selected_project: str | None,
    project_file: str | None = None,
    safe_inputs: Mapping[str, Any] | None = None,
    unit_dispatch_metadata: Mapping[str, Any] | None = None,
    request_id: str | None = None,
    launch_submitted_at: str | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Persist a durable typed-launch bundle for an already planned request."""
    return _write_direct_typed_launch_bundle(
        prompt=prompt,
        expanded_prompt=expanded_prompt,
        typed_plan=typed_plan,
        source_cwd=source_cwd,
        source_surface=source_surface,
        selected_project=selected_project,
        project_file=project_file,
        safe_inputs=safe_inputs,
        unit_dispatch_metadata=unit_dispatch_metadata,
        request_id=request_id,
        launch_submitted_at=launch_submitted_at,
    )


@launch_project_scope()
def dispatch_direct_typed_launch(
    prompt: str,
    *,
    source_surface: str,
    source_cwd: str | None = None,
    safe_inputs: Mapping[str, Any] | None = None,
    spawn_coordinator: bool = True,
    prompt_origin: PromptOrigin | None = "typed",
    prompt_source_surface: str | None = None,
) -> tuple[ApprovedLaunchDispatchResult, Path] | None:
    """Plan, persist, and admit a user-initiated typed launch.

    Returns ``None`` when the expanded prompt has no active ``%if`` / ``%proc``.

    The admission engine spawns children that never pass through the
    classifying launch funnels, so *prompt_origin* is published into this
    process's environment for the duration of the dispatch: spawned
    children inherit it ambiently and their runners persist it.
    """
    from sase.agent.launch_admission import dispatch_typed_launch_request
    from sase.agent.launch_submission import capture_launch_submitted_at
    from sase.core.agent_launch_facade import sanitize_condition_inputs
    from sase.macro.directives import DirectiveError, has_typed_launch_directive
    from sase.agent.start_refusal import StartRefusedError
    from sase.project_tags import ProjectTagError

    launch_submitted_at = capture_launch_submitted_at()
    try:
        from sase.agent.launch_configured import remember_launch_targets

        remember_launch_targets(prompt)
        expanded_prompt = expand_prompt_for_typed_launch(prompt)
    except (DirectiveError, ProjectTagError, StartRefusedError) as exc:
        raise LaunchRequestError("invalid_request", "prompt", str(exc)) from exc
    if not has_typed_launch_directive(expanded_prompt):
        return None
    cwd = source_cwd or str(Path.cwd())
    selected_project = resolve_typed_launch_selected_project(expanded_prompt)
    typed_plan = prepare_typed_launch_plan(
        expanded_prompt, selected_project=selected_project
    )
    sanitized = sanitize_condition_inputs(dict(safe_inputs or {}))
    bundle_dir, payload = _write_direct_typed_launch_bundle(
        prompt=prompt,
        expanded_prompt=expanded_prompt,
        typed_plan=typed_plan,
        source_cwd=cwd,
        source_surface=source_surface,
        selected_project=selected_project,
        safe_inputs=sanitized,
        launch_submitted_at=launch_submitted_at,
    )
    cwd_path = Path(cwd).expanduser()
    original_cwd = Path.cwd()
    from sase.agent.launch_provenance import (
        PROMPT_ORIGIN_ENV,
        PROMPT_SOURCE_SURFACE_ENV,
        normalize_prompt_origin,
        normalize_prompt_source_surface,
    )

    resolved_origin = normalize_prompt_origin(prompt_origin)
    # A generated downgrade (e.g. a generated relaunch carrying %if/%proc)
    # must survive: only upgrade an unset ambient, never a valid stamp.
    preset_origin = os.environ.get(PROMPT_ORIGIN_ENV)
    if preset_origin not in ("typed", "generated", "unknown"):
        preset_origin = None
    if preset_origin is None:
        preset_origin = resolved_origin
    preset_surface = os.environ.get(PROMPT_SOURCE_SURFACE_ENV) or (
        normalize_prompt_source_surface(prompt_source_surface or source_surface)
    )
    prev_origin = os.environ.get(PROMPT_ORIGIN_ENV)
    prev_surface = os.environ.get(PROMPT_SOURCE_SURFACE_ENV)
    os.environ[PROMPT_ORIGIN_ENV] = preset_origin
    os.environ[PROMPT_SOURCE_SURFACE_ENV] = preset_surface
    try:
        if cwd_path.is_dir() and cwd_path.resolve() != original_cwd:
            os.chdir(cwd_path)
        result = dispatch_typed_launch_request(
            bundle_dir,
            payload,
            spawn_coordinator=spawn_coordinator,
        )
    finally:
        if Path.cwd() != original_cwd:
            os.chdir(original_cwd)
        if prev_origin is None:
            os.environ.pop(PROMPT_ORIGIN_ENV, None)
        else:
            os.environ[PROMPT_ORIGIN_ENV] = prev_origin
        if prev_surface is None:
            os.environ.pop(PROMPT_SOURCE_SURFACE_ENV, None)
        else:
            os.environ[PROMPT_SOURCE_SURFACE_ENV] = prev_surface
    return result, bundle_dir


def typed_launch_run_message(result: ApprovedLaunchDispatchResult) -> str:
    """Return unit/admission language for a typed ``run.launch`` outcome."""
    summary = result.summary
    if summary is None:
        count = result.launched_count
        noun = "launch unit" if count == 1 else "launch units"
        return f"Launched {count} {noun}"
    total = int(summary.total)
    launched = int(summary.launched)
    noun = "launch unit" if total == 1 else "launch units"
    if not result.admission_complete:
        return f"Accepted {total} {noun}; admission continues in the background"
    parts = [f"Launched {launched} of {total} {noun}"]
    if summary.skipped:
        parts.append(f"{int(summary.skipped)} skipped")
    if summary.condition_errors:
        parts.append(f"{int(summary.condition_errors)} condition error(s)")
    if summary.launch_errors:
        parts.append(f"{int(summary.launch_errors)} launch error(s)")
    return "; ".join(parts)


def typed_launch_run_payload(
    result: ApprovedLaunchDispatchResult,
    bundle_dir: Path,
    *,
    unresolved_names: tuple[str, ...] = (),
) -> dict[str, object]:
    """Build the durable ``run.launch`` success payload for typed dispatch."""
    from sase.core.agent_launch_wire import agent_launch_wire_to_json_dict
    from sase.macro.unresolved import format_unresolved_references_toast

    identities = _unit_identities(admission_dir(bundle_dir) / UNITS_DIRNAME)
    unit_results: list[dict[str, object]] = []
    for item in result.unit_results:
        entry: dict[str, object] = {
            "logical_id": item.logical_id,
            "outcome": item.outcome,
        }
        if item.message:
            entry["message"] = item.message
        identity = identities.get(item.logical_id)
        if identity:
            entry["identity"] = identity
        unit_results.append(entry)
    payload: dict[str, object] = {
        "count": len(result.results),
        "pids": [item.pid for item in result.results],
        "results": [_serialize_agent_result(item) for item in result.results],
        "request_agents_refresh": True,
        "schedule_agents_refresh": True,
        "admission_complete": bool(result.admission_complete),
    }
    if result.plan_digest:
        payload["plan_digest"] = result.plan_digest
    if result.summary is not None:
        payload["admission_summary"] = agent_launch_wire_to_json_dict(result.summary)
    if unit_results:
        payload["unit_results"] = unit_results
    warnings = launch_notices()
    if unresolved_names:
        warnings.insert(0, format_unresolved_references_toast(tuple(unresolved_names)))
    if warnings:
        payload["warning_messages"] = warnings
    return payload


def _unit_identities(units_dir: Path) -> dict[str, str]:
    if not units_dir.is_dir():
        return {}
    identities: dict[str, str] = {}
    for path in units_dir.glob("*.json"):
        receipt = read_json(path)
        if not isinstance(receipt, dict):
            continue
        logical_id = receipt.get("logical_id")
        identity = receipt.get("identity")
        if isinstance(logical_id, str) and logical_id and isinstance(identity, str):
            identities[logical_id] = identity
    return identities


def _serialize_agent_result(result: object) -> dict[str, object]:
    return {
        "agent_name": getattr(result, "agent_name", None),
        "artifacts_dir": getattr(result, "artifacts_dir", ""),
        "cl_name": getattr(result, "cl_name", ""),
        "output_path": getattr(result, "output_path", ""),
        "pid": getattr(result, "pid", 0),
        "project_file": getattr(result, "project_file", ""),
        "project_name": getattr(result, "project_name", ""),
        "timestamp": getattr(result, "timestamp", ""),
        "workflow_name": getattr(result, "workflow_name", ""),
        "workspace_dir": getattr(result, "workspace_dir", ""),
        "workspace_num": getattr(result, "workspace_num", 0),
    }


__all__ = [
    "DIRECT_TYPED_LAUNCH_KIND",
    "dispatch_direct_typed_launch",
    "typed_launch_run_message",
    "typed_launch_run_payload",
    "write_typed_launch_bundle",
]
