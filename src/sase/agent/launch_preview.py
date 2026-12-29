"""Read-only launch preview and approval request payloads."""

from __future__ import annotations

import hashlib
import re
import time
from collections import Counter
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

from sase.agent.launch_executor_types import LaunchExecutionContext
from sase.core.agent_launch_wire import (
    LaunchFanoutPlanWire,
    agent_launch_wire_to_json_dict,
)

LAUNCH_PREVIEW_SCHEMA_VERSION = 1
LAUNCH_REQUEST_FILE = "launch_request.json"
LAUNCH_PREVIEW_FILE = "launch_preview.md"
LAUNCH_RESPONSE_FILE = "launch_response.json"


def _new_launch_request_id() -> str:
    """Return a globally unique host-side launch approval request id."""
    return f"launch-{uuid4()}"


def build_launch_preview_request(
    *,
    plan: LaunchFanoutPlanWire,
    context: LaunchExecutionContext,
    source_surface: str,
    request_id: str | None = None,
    submitted_prompt: str | None = None,
    created_at_unix: float | None = None,
    slot_contexts: Mapping[int, LaunchExecutionContext] | None = None,
    slot_labels: Mapping[int, str] | None = None,
    slot_count_exact: bool = True,
    slot_extra_env: Mapping[int, Mapping[str, str]] | None = None,
    slot_planned_names: Mapping[int, str | None] | None = None,
    response_file: str = LAUNCH_RESPONSE_FILE,
) -> dict[str, Any]:
    """Build a deterministic launch preview/request payload.

    The payload records the already-normalized fanout graph and host context
    without claiming workspaces or spawning child processes.

    *slot_labels* names the workspace a slot's own prompt picks. Pass
    ``slot_count_exact=False`` when the launch could start more than *plan*.
    """
    created = time.time() if created_at_unix is None else created_at_unix
    request_id = request_id or _new_launch_request_id()
    slots: list[dict[str, Any]] = []
    kinds: Counter[str] = Counter()
    models: Counter[str] = Counter()
    for slot in plan.slots:
        slot_ctx = (
            slot_contexts.get(slot.slot_index, context) if slot_contexts else context
        )
        env = dict(slot_extra_env.get(slot.slot_index, {})) if slot_extra_env else {}
        planned_name = (
            slot_planned_names.get(slot.slot_index) if slot_planned_names else None
        )
        kinds[slot.launch_kind] += 1
        parsed_model, alias_overrides = _model_directives_for_preview(slot.prompt)
        model = slot.model or parsed_model
        if model:
            models[model] += 1
        slots.append(
            {
                "slot_index": slot.slot_index,
                "launch_kind": slot.launch_kind,
                "prompt": slot.prompt,
                "prompt_snippet": _prompt_snippet(slot.prompt),
                "prompt_sha256": _sha256(slot.prompt),
                "planned_name": planned_name,
                "timestamp": slot.timestamp,
                "workflow_name": slot.workflow_name,
                "model": model,
                "model_alias_overrides": alias_overrides,
                "repeat_name": slot.repeat_name,
                "wait_for_previous": slot.wait_for_previous,
                "name_generated": slot.name_generated,
                "workspace": _context_preview(slot_ctx),
                "workspace_label": (slot_labels or {}).get(slot.slot_index),
                "extra_env_keys": sorted(env),
                "hold": _hold_fields_for_preview(slot.prompt),
            }
        )

    return {
        "schema_version": LAUNCH_PREVIEW_SCHEMA_VERSION,
        "request_id": request_id,
        "created_at_unix": created,
        "source_surface": source_surface,
        "all_or_nothing": True,
        "response_file": response_file,
        "submitted_prompt_snippet": (
            None if submitted_prompt is None else _prompt_snippet(submitted_prompt)
        ),
        "submitted_prompt_sha256": (
            None if submitted_prompt is None else _sha256(submitted_prompt)
        ),
        "launch_kind": plan.launch_kind,
        "slot_count": len(slots),
        "slot_count_exact": slot_count_exact,
        "fanout_counts": {
            "slots": len(slots),
            "launch_kinds": dict(sorted(kinds.items())),
            "models": dict(sorted(models.items())),
        },
        "plan": agent_launch_wire_to_json_dict(plan),
        "slots": slots,
    }


def render_launch_preview_markdown(request: Mapping[str, Any]) -> str:
    """Render a human-readable launch preview with complete prompts."""
    slots = [slot for slot in request.get("slots", []) if isinstance(slot, Mapping)]
    clan_annotations = _clan_annotations_for_preview(slots)
    declared_slot_count = int(request.get("slot_count") or 0)
    slot_count = max(declared_slot_count, len(slots))
    source = str(request.get("source_surface") or "unknown")
    request_id = str(request.get("request_id") or "")
    policy = "all-or-nothing" if request.get("all_or_nothing") else "batch"
    at_least = "" if request.get("slot_count_exact", True) else "at least "
    summary = [
        f"**{at_least}{_agent_count_label(slot_count)}**",
        f"source `{source}`",
        policy,
    ]
    model_summary = _model_summary_for_preview(request)
    if model_summary:
        summary.append(f"models {model_summary}")
    if request_id:
        summary.append(f"request `{request_id}`")
    lines = [
        "# Launch Preview",
        "",
        " · ".join(summary),
        "",
    ]
    setups = request.get("project_setups")
    if setups:
        lines.extend(["## Project setup before launch", ""])
        lines.extend(f"- {setup}" for setup in setups)
        lines.append("")
    typed_plan = request.get("typed_plan")
    if isinstance(typed_plan, Mapping):
        digest = str(
            typed_plan.get("content_digest") or request.get("plan_digest") or ""
        )
        preview_lines = [
            str(line)
            for line in typed_plan.get("approval_preview") or []
            if str(line).strip()
        ]
        if digest or preview_lines:
            lines.extend(["## Typed launch plan", ""])
            display = str(
                request.get("selected_project_display")
                or request.get("selected_project")
                or ""
            )
            if display:
                lines.append(f"project `{display}`")
                lines.append("")
            if digest:
                lines.append(f"digest `{digest[:12]}`")
                lines.append("")
            for line in preview_lines:
                lines.append(f"- {line}")
            lines.append("")
    continuation_lines = _requester_continuation_preview_lines(request)
    if continuation_lines:
        lines.extend(continuation_lines)
        lines.append("")
    holds_lines = _holds_preview_lines(request)
    if holds_lines:
        lines.extend(holds_lines)
        lines.append("")
    for ordinal, (slot, clan_annotation) in enumerate(
        zip(slots, clan_annotations, strict=True),
        start=1,
    ):
        name = str(slot.get("planned_name") or "assigned at spawn")
        model = str(slot.get("model") or "default")
        alias_overrides = slot.get("model_alias_overrides")
        override_suffix = _format_alias_overrides(alias_overrides)
        kind = str(slot.get("launch_kind") or "agent")
        prompt = str(slot.get("prompt") or "")
        prompt_sha256 = str(slot.get("prompt_sha256") or "")
        prompt_sha_short = prompt_sha256[:12] if prompt_sha256 else "unknown"
        opening_fence, closing_fence = _markdown_code_fence(prompt, "sase")
        lines.extend(
            [
                f"## Agent {ordinal} of {slot_count} · {_slot_workspace_label(slot)}",
                "",
                f"model `{model}`{override_suffix} · kind `{kind}` · name `{name}`",
                "",
            ]
        )
        if clan_annotation is not None:
            lines.extend([f"clan `{clan_annotation}`", ""])
        tab_annotation = _tab_annotation_for_preview(prompt)
        if tab_annotation is not None:
            lines.extend([f"tab `{tab_annotation}`", ""])
        lines.append(opening_fence)
        lines.extend(prompt.split("\n") if prompt else [""])
        lines.extend(
            [
                closing_fence,
                "",
                f"SHA-256 `{prompt_sha_short}`",
                "",
            ]
        )
    return "\n".join(lines).rstrip() + "\n"


def _clan_annotations_for_preview(
    slots: list[Mapping[str, Any]],
) -> list[str | None]:
    """Describe clan membership without spawning."""
    from sase.agent.multi_prompt_reference_directives import (
        extract_static_clan_directive,
    )

    annotations: list[str | None] = []
    for slot in slots:
        prompt = str(slot.get("prompt") or "")
        try:
            directive = extract_static_clan_directive(prompt)
            if directive is None:
                annotations.append(None)
            elif directive.tribe:
                annotations.append(f"{directive.name}` · tribe `@{directive.tribe}")
            else:
                annotations.append(directive.name)
        except Exception:
            # Preview rendering remains best-effort; launch validation owns
            # malformed directives and will report the precise error.
            annotations.append(None)
    return annotations


def _tab_annotation_for_preview(prompt: str) -> str | None:
    """Return the ``Tab:`` field value for a slot prompt, if it has one."""
    try:
        from sase.macro.directive_edit import scan_tab_directive

        scan = scan_tab_directive(prompt)
    except Exception:
        # Preview rendering remains best-effort; launch validation owns
        # malformed directives and will report the precise error.
        return None
    if scan is None or scan.error:
        return None
    if scan.tab is not None:
        return scan.tab
    if scan.explicit_default:
        return "main (default)"
    return None


def _slot_workspace_label(slot: Mapping[str, Any]) -> str:
    """Name where a slot launches: its own workspace, else the requester's."""
    label = slot.get("workspace_label")
    if isinstance(label, str) and label:
        return label
    workspace = slot.get("workspace")
    project = workspace.get("project_name") if isinstance(workspace, Mapping) else None
    if not isinstance(project, str) or not project:
        return "unknown project"
    from sase.project_display_names import project_display_name_for

    return project_display_name_for(project)


def _agent_count_label(count: int) -> str:
    noun = "agent" if count == 1 else "agents"
    return f"{count} {noun}"


def _markdown_code_fence(text: str, language: str) -> tuple[str, str]:
    longest_backtick_run = max(
        (len(match.group(0)) for match in re.finditer(r"`+", text)),
        default=0,
    )
    fence = "`" * max(3, longest_backtick_run + 1)
    return f"{fence}{language}", fence


def _model_summary_for_preview(request: Mapping[str, Any]) -> str | None:
    """Return a compact, stable model list for the preview header."""
    seen: set[str] = set()
    ordered: list[str] = []
    counts: Counter[str] = Counter()
    for slot in request.get("slots", []):
        if not isinstance(slot, Mapping):
            continue
        model = str(slot.get("model") or "").strip()
        if not model:
            continue
        counts[model] += 1
        if model in seen:
            continue
        seen.add(model)
        ordered.append(model)
    if not ordered:
        return None
    return ", ".join(
        f"`{model}`" if counts[model] == 1 else f"`{model}` x{counts[model]}"
        for model in ordered
    )


def _requester_continuation_preview_lines(
    request: Mapping[str, Any],
) -> list[str]:
    continuation = request.get("requester_continuation")
    if not isinstance(continuation, Mapping):
        return []
    mode = str(continuation.get("mode") or "unknown")
    checkpoint = str(continuation.get("checkpoint") or "").strip()
    resume_branches = [
        str(branch) for branch in continuation.get("resume_branches") or []
    ]
    lines = [
        "## Requester continuation",
        "",
        f"mode `{mode}`",
    ]
    if resume_branches:
        lines.append(f"resume branches `{', '.join(resume_branches)}`")
    if checkpoint:
        lines.append(f"checkpoint `{checkpoint}`")
    return lines


def _model_directives_for_preview(prompt: str) -> tuple[str | None, dict[str, str]]:
    """Return parsed ``%model`` fields for read-only launch previews."""
    try:
        from sase.macro.directives import extract_prompt_directives

        _, directives = extract_prompt_directives(prompt)
    except Exception:
        return None, {}
    return directives.model, dict(directives.model_alias_overrides)


def _hold_fields_for_preview(prompt: str) -> dict[str, Any] | None:
    """Return parsed ``%hold`` fields for read-only launch previews."""
    try:
        from sase.macro.directives import extract_prompt_directives

        _, directives = extract_prompt_directives(prompt)
    except Exception:
        return None
    return dict(directives.hold) if directives.hold else None


def _holds_preview_lines(request: Mapping[str, Any]) -> list[str]:
    """Render a ``## Holds`` section listing every held slot or typed unit."""
    entries: list[tuple[str, Mapping[str, Any], str | None]] = []
    slots = [slot for slot in request.get("slots", []) if isinstance(slot, Mapping)]
    slot_count = max(int(request.get("slot_count") or 0), len(slots))
    for ordinal, slot in enumerate(slots, start=1):
        hold = slot.get("hold")
        if not isinstance(hold, Mapping) or not hold:
            continue
        workspace = slot.get("workspace")
        project = (
            workspace.get("project_name") if isinstance(workspace, Mapping) else None
        )
        entries.append(
            (
                f"Agent {ordinal} of {slot_count}",
                hold,
                project if isinstance(project, str) else None,
            )
        )
    typed_plan = request.get("typed_plan")
    if isinstance(typed_plan, Mapping):
        selected_project = request.get("selected_project")
        project = selected_project if isinstance(selected_project, str) else None
        for unit in typed_plan.get("units") or []:
            if not isinstance(unit, Mapping):
                continue
            payload = unit.get("payload")
            if not isinstance(payload, Mapping):
                continue
            hold = payload.get("hold")
            if not isinstance(hold, Mapping) or not hold:
                continue
            entries.append((_typed_unit_hold_label(unit, payload), hold, project))
    if not entries:
        return []
    lines = ["## Holds", ""]
    for label, hold, project in entries:
        lines.extend(_hold_entry_preview_lines(label, hold, project))
    return lines[:-1] if lines[-1] == "" else lines


def _typed_unit_hold_label(unit: Mapping[str, Any], payload: Mapping[str, Any]) -> str:
    logical_id = str(unit.get("logical_id") or "")
    if payload.get("kind") == "proc":
        name = payload.get("shell_name") or payload.get("label") or logical_id
        return f"proc `{name}`"
    name = payload.get("identity") or logical_id
    return f"agent `{name}`"


def _hold_entry_preview_lines(
    label: str, hold: Mapping[str, Any], project: str | None
) -> list[str]:
    from sase.config.core import (
        get_agent_hold_default_ttl_seconds,
        get_agent_hold_max_ttl_seconds,
    )
    from sase.core.agent_hold_facade import (
        format_pending_capture,
        preview_pending_capture,
    )
    from sase.macro.hold_directive import format_hold_directive

    directive = format_hold_directive(dict(hold)) or "%hold"
    scope = str(hold.get("scope") or "project")
    default_seconds = get_agent_hold_default_ttl_seconds()
    max_seconds = get_agent_hold_max_ttl_seconds()
    ttl_seconds = hold.get("ttl_seconds")
    resolved_seconds = (
        float(ttl_seconds)
        if isinstance(ttl_seconds, (int, float)) and not isinstance(ttl_seconds, bool)
        else default_seconds
    )
    resolved_seconds = min(resolved_seconds, max_seconds)
    lines = [
        f"### {label}",
        "",
        f"`{directive}`",
        "",
        f"scope `{scope}` · ttl `{_format_seconds_preview(resolved_seconds)}` "
        f"(default `{_format_seconds_preview(default_seconds)}`, "
        f"cap `{_format_seconds_preview(max_seconds)}`)",
    ]
    if hold.get("pending") and (scope == "host" or project is not None):
        capture_text = format_pending_capture(
            preview_pending_capture(scope, project=project)
        )
        if capture_text:
            lines.extend(["", capture_text])
    if hold.get("future") and scope == "host":
        lines.extend(
            [
                "",
                "**warning:** `future` combined with `scope=host` holds every "
                "project's future launches.",
            ]
        )
    lines.append("")
    return lines


def _format_seconds_preview(value: float) -> str:
    if value == int(value):
        return f"{int(value)}s"
    return f"{value}s"


def _format_alias_overrides(value: object) -> str:
    if not isinstance(value, Mapping) or not value:
        return ""
    rendered = ", ".join(
        f"{key} → {item}"
        for key, item in sorted(value.items())
        if isinstance(key, str) and isinstance(item, str)
    )
    return f" · alias overrides: {rendered}" if rendered else ""


def _context_preview(context: LaunchExecutionContext) -> dict[str, Any]:
    vcs_workflow_type: str | None = None
    vcs_ref: str | None = None
    if context.vcs_ref is not None:
        vcs_workflow_type, vcs_ref = context.vcs_ref
    return {
        "cl_name": context.cl_name,
        "project_file": context.project_file,
        "project_name": context.project_name,
        "update_target": context.update_target,
        "history_sort_key": context.history_sort_key,
        "is_home_mode": context.is_home_mode,
        "vcs_workflow_type": vcs_workflow_type,
        "vcs_ref": vcs_ref,
        "deferred_workspace": context.deferred_workspace,
        "workspace_num": context.workspace_num,
        "workspace_dir": context.workspace_dir,
        "use_preallocated_workspace": context.use_preallocated_workspace,
    }


def _prompt_snippet(prompt: str, *, limit: int = 500) -> str:
    text = " ".join(prompt.split())
    if len(text) <= limit:
        return text
    return f"{text[: limit - 3]}..."


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


__all__ = [
    "LAUNCH_PREVIEW_FILE",
    "LAUNCH_PREVIEW_SCHEMA_VERSION",
    "LAUNCH_REQUEST_FILE",
    "LAUNCH_RESPONSE_FILE",
    "build_launch_preview_request",
    "render_launch_preview_markdown",
]
