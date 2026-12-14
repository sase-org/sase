"""Validation and preview planning for launch approval requests."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.agent.launch_request_types import (
    LAUNCH_REQUEST_SCHEMA_VERSION,
    LaunchRequestError,
)
from sase.plan_chain import agent_session_role_value, agent_session_value


def normalize_request_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    schema_version = payload.get("schema_version")
    if schema_version != LAUNCH_REQUEST_SCHEMA_VERSION:
        raise LaunchRequestError(
            "invalid_schema",
            "schema_version",
            f"schema_version must be {LAUNCH_REQUEST_SCHEMA_VERSION}",
        )

    prompt = payload.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip():
        raise LaunchRequestError("invalid_request", "prompt", "prompt is required")

    reason = payload.get("reason")
    if reason is None:
        reason = "Detached launch requested."
    if not isinstance(reason, str) or not reason.strip():
        raise LaunchRequestError("invalid_request", "reason", "reason is required")

    approval = payload.get("approval", "required")
    if approval != "required":
        raise LaunchRequestError(
            "unsupported_approval",
            "approval",
            "only approval='required' is supported",
        )

    raw_max_slots = payload.get("max_slots", 1)
    try:
        max_slots = int(raw_max_slots)
    except (TypeError, ValueError) as exc:
        raise LaunchRequestError(
            "invalid_request", "max_slots", "max_slots must be an integer"
        ) from exc
    if max_slots < 1:
        raise LaunchRequestError(
            "invalid_request", "max_slots", "max_slots must be at least 1"
        )

    normalized: dict[str, Any] = {
        "schema_version": LAUNCH_REQUEST_SCHEMA_VERSION,
        "prompt": prompt,
        "reason": reason,
        "approval": approval,
        "max_slots": max_slots,
    }
    if "requester_continuation" in payload:
        normalized["requester_continuation"] = payload["requester_continuation"]
    # legacy agent-family spelling: pre-rename launch requests carry
    # ``family_type``; new writers emit only ``agent_session_type``.
    raw_session_type = payload.get("agent_session_type")
    if raw_session_type is None:
        raw_session_type = payload.get("family_type")
    if raw_session_type is not None:
        if not isinstance(raw_session_type, str) or not raw_session_type.strip():
            raise LaunchRequestError(
                "invalid_request",
                "agent_session_type",
                "agent_session_type must be a string",
            )
        normalized["agent_session_type"] = raw_session_type
    return normalized


def build_preview_plan(prompt: str) -> tuple[str, Any]:
    from sase.agent.launch_request_types import LaunchRequestError
    from sase.agent.multi_prompt import parse_multi_prompt
    from sase.agent.macro_swarm import expand_macro_swarms_with_metadata
    from sase.project_aliases import canonicalize_project_aliases_in_prompt
    from sase.macro._parsing import (
        normalize_default_vcs_workflow,
        normalize_default_vcs_workflow_segment,
    )

    if "+" in prompt:
        # Surface tag validation errors in the LaunchApproval preview (D3),
        # before canonicalization expands resolved tags out of sight.
        try:
            from sase.project_tags import (
                ProjectTagError,
                validate_project_tags_for_launch,
            )

            validate_project_tags_for_launch(prompt)
        except ProjectTagError as exc:
            raise LaunchRequestError("invalid_request", "prompt", str(exc)) from exc
        except Exception:  # noqa: BLE001 - cold catalog fails open here.
            pass
    submitted = canonicalize_project_aliases_in_prompt(prompt)
    multi = parse_multi_prompt(submitted)
    expanded_records = expand_macro_swarms_with_metadata(
        multi.segments, multi.local_macros
    )
    expanded_segments = [record.prompt for record in expanded_records]
    if not expanded_segments:
        from sase.core.agent_launch_facade import plan_fake_fanout

        return "", plan_fake_fanout("multi_prompt", [])
    if len(expanded_segments) > 1:
        from sase.core.agent_launch_facade import plan_fake_fanout

        normalized_segments = [
            normalize_default_vcs_workflow_segment(segment)
            for segment in expanded_segments
        ]
        return "\n---\n".join(normalized_segments), plan_fake_fanout(
            "multi_prompt", normalized_segments
        )

    query = normalize_default_vcs_workflow(expanded_segments[0])

    from sase.core.agent_launch_facade import plan_agent_launch_fanout, plan_fake_fanout

    repeat_plan = plan_agent_launch_fanout(query, launch_kind="repeat")
    if repeat_plan.slots:
        return query, repeat_plan

    from sase.macro.directives import plan_prompt_fanout_variants

    fanout_plan = plan_prompt_fanout_variants(query)
    if fanout_plan is None and "#" in query:
        from sase.macro.processor import (
            LAUNCH_DEFERRED_MACRO_NAMES,
            process_macro_references,
            prompt_may_reference_macro,
        )

        if prompt_may_reference_macro(query):
            expanded = process_macro_references(
                query,
                defer_macro_names=LAUNCH_DEFERRED_MACRO_NAMES,
            )
            fanout_plan = plan_prompt_fanout_variants(expanded)
    if fanout_plan is not None:
        return query, fanout_plan
    return query, plan_fake_fanout("single", [query])


def expand_prompt_for_typed_launch(prompt: str) -> str:
    """Recursively expand macros without injecting a default VCS tag.

    ``normalize_default_vcs_workflow`` inserts ``#git:home`` after a leading
    directive prefix, which splits ``%if::`` / ``%proc(...)::`` from the fence
    they own. Typed planning therefore expands first and lets later agent
    dispatch apply the default VCS tag to remaining agent prose.
    """
    from sase.agent.multi_prompt import parse_multi_prompt
    from sase.agent.macro_swarm import expand_macro_swarms_with_metadata
    from sase.agent.project_axis import split_unit_by_project
    from sase.project_aliases import canonicalize_project_aliases_in_prompt
    from sase.macro.directives import has_typed_launch_directive
    from sase.macro.processor import (
        LAUNCH_DEFERRED_MACRO_NAMES,
        process_macro_references,
        prompt_may_reference_macro,
    )

    submitted = canonicalize_project_aliases_in_prompt(prompt)
    multi = parse_multi_prompt(submitted)
    expanded_records = expand_macro_swarms_with_metadata(
        multi.segments, multi.local_macros
    )
    expanded_segments = [record.prompt for record in expanded_records]
    expanded: list[str] = []
    for segment in expanded_segments:
        if "#" in segment and prompt_may_reference_macro(segment):
            segment = process_macro_references(
                segment,
                defer_macro_names=LAUNCH_DEFERRED_MACRO_NAMES,
            )
        # Admission records one agent per unit, and a process runs in one
        # project, so a typed segment becomes one unit per project.
        expanded.extend(
            split_unit_by_project(segment)
            if has_typed_launch_directive(segment)
            else [segment]
        )
    return "\n---\n".join(expanded)


def resolve_typed_launch_selected_project(expanded_prompt: str) -> str | None:
    """Return the canonical project for a typed plan, or ``None``.

    An explicit known ``#gh:`` / ``#git:`` ref wins over the current launch
    context. Implicit ``home`` never overrides that ref, and this helper does
    not invent workspace 0.
    """
    from sase.agent.launch_cwd_common import resolve_known_project_vcs_launch_ref
    from sase.main.utils import ensure_project_file_and_get_workspace_num

    known = resolve_known_project_vcs_launch_ref(expanded_prompt)
    if known is not None:
        return known.ref
    project_file, _workspace_num, project_name = (
        ensure_project_file_and_get_workspace_num(create_missing=False)
    )
    if project_file is None or not project_name or project_name == "home":
        return None
    return project_name


def typed_launch_project_display_name(selected_project: str | None) -> str | None:
    """Return the configured label for *selected_project*."""
    if not selected_project:
        return None
    from sase.project_display_names import project_display_name_for

    return project_display_name_for(selected_project)


def prepare_typed_launch_plan(
    expanded_prompt: str,
    *,
    selected_project: str | None = None,
    launch_kind: str = "multi_prompt",
) -> dict[str, Any]:
    """Build a serialized typed launch plan from an already expanded prompt.

    Side-effect-free aside from the Rust planner call. Grammar, graph
    validation, and unit classification stay in ``sase-core``.
    """
    from sase.core.agent_launch_facade import plan_typed_launch_units
    from sase.core.agent_launch_wire import agent_launch_wire_to_json_dict
    from sase.macro.directives import DirectiveError

    try:
        plan = plan_typed_launch_units(
            expanded_prompt,
            launch_kind=launch_kind,
            selected_project=selected_project,
        )
    except DirectiveError as exc:
        raise LaunchRequestError("invalid_request", "prompt", str(exc)) from exc
    except (TypeError, ValueError) as exc:
        raise LaunchRequestError("invalid_request", "typed_plan", str(exc)) from exc
    for diagnostic in plan.diagnostics:
        if str(diagnostic.severity).lower() == "error":
            raise LaunchRequestError(
                "invalid_request",
                diagnostic.logical_id or "prompt",
                diagnostic.message,
            )
    return dict(agent_launch_wire_to_json_dict(plan))


def preview_context() -> Any:
    from sase.agent.launch_executor import LaunchExecutionContext
    from sase.core.paths import sase_projects_dir
    from sase.main.utils import ensure_project_file_and_get_workspace_num

    project_file, workspace_num, project_name = (
        ensure_project_file_and_get_workspace_num(create_missing=False)
    )
    is_home_mode = project_file is None
    if is_home_mode:
        from sase.ace.patch.project_spec_path import preferred_project_spec_path

        project_name = "home"
        home_dir = str(sase_projects_dir() / "home")
        project_file = preferred_project_spec_path(home_dir, "home")

    assert project_file is not None
    assert project_name is not None
    return LaunchExecutionContext(
        cl_name=project_name,
        project_file=project_file,
        project_name=project_name,
        is_home_mode=is_home_mode,
        workspace_num=workspace_num,
        workspace_dir=str(Path.cwd()) if is_home_mode else None,
    )


def requester_context() -> dict[str, str]:
    keys = (
        "SASE_AGENT",
        "SASE_AGENT_NAME",
        "SASE_ARTIFACTS_DIR",
        "SASE_AGENT_WORKFLOW_NAME",
        "SASE_BEAD_ID",
        "SASE_ACTIVE_PROJECT_DIR",
        "SASE_PROJECT",
    )
    context = {key: value for key in keys if (value := os.environ.get(key))}
    context.update(_agent_meta_requester_context(context.get("SASE_ARTIFACTS_DIR")))
    return context


def _agent_meta_requester_context(artifacts_dir: str | None) -> dict[str, str]:
    if not artifacts_dir:
        return {}
    try:
        raw = json.loads(
            (Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
        )
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return {}
    if not isinstance(raw, Mapping):
        return {}
    selected = (
        "name",
        "agent_clan",
        "workspace_dir",
        "workspace_num",
        "project_name",
        "cl_name",
        "timestamp",
        "parent_agent_name",
    )
    context: dict[str, str] = {}
    for key in selected:
        value = raw.get(key)
        if isinstance(value, str) and value.strip():
            context[f"agent_meta.{key}"] = value.strip()
        elif isinstance(value, int) and not isinstance(value, bool):
            context[f"agent_meta.{key}"] = str(value)
    for meta_key, context_key in (
        (agent_session_value(raw), "agent_meta.agent_session"),
        (agent_session_role_value(raw), "agent_meta.agent_session_role"),
    ):
        if isinstance(meta_key, str) and meta_key.strip():
            context[context_key] = meta_key.strip()
    return context
