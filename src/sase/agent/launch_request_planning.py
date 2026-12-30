"""Validation and preview planning for launch approval requests."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.agent.launch_request_types import (
    LAUNCH_REQUEST_SCHEMA_VERSION,
    LaunchRequestError,
)
from sase.plan_chain import agent_session_role_value, agent_session_value

if TYPE_CHECKING:
    from sase.agent.launch_executor_types import LaunchExecutionContext
    from sase.agent.launch_slots import LaunchSlotPlan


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


def build_preview_plan(prompt: str) -> LaunchSlotPlan:
    """Return everything an approved *prompt* will start."""
    from sase.agent.launch_slots import plan_launch_slots
    from sase.agent.start_refusal import StartRefusedError
    from sase.project_tags import ProjectTagError

    try:
        from sase.agent.launch_configured import remember_launch_targets

        remember_launch_targets(prompt)
        return plan_launch_slots(prompt, approval=True)
    except (ProjectTagError, StartRefusedError) as exc:
        raise LaunchRequestError("invalid_request", "prompt", str(exc)) from exc


def preview_slot_contexts(plan: LaunchSlotPlan) -> dict[int, LaunchExecutionContext]:
    """Return the launch context of each slot that names a known project.

    Contexts come from the project catalog alone: previewing never clones,
    claims, or enables anything.
    """
    from sase.ace.patch.project_spec_path import preferred_project_spec_path
    from sase.agent.launch_executor_types import LaunchExecutionContext
    from sase.core.paths import sase_projects_dir

    contexts: dict[int, LaunchExecutionContext] = {}
    for index, slot in enumerate(plan.slots):
        if slot.project is None:
            continue
        key = slot.project.key
        workflow = slot.project.workflow_type
        contexts[index] = LaunchExecutionContext(
            cl_name=key,
            project_file=preferred_project_spec_path(
                str(sase_projects_dir() / key), key
            ),
            project_name=key,
            is_home_mode=key == "home",
            vcs_ref=(workflow, key) if workflow is not None else None,
        )
    return contexts


def preview_slot_labels(plan: LaunchSlotPlan) -> dict[int, str]:
    """Return what to call the workspace of each slot that names one."""
    return {
        index: slot.project.name if slot.project is not None else slot.workspace_ref
        for index, slot in enumerate(plan.slots)
        if slot.workspace_ref is not None
    }


def expand_prompt_for_typed_launch(prompt: str) -> str:
    """Recursively expand macros without injecting a default VCS tag.

    ``normalize_default_vcs_workflow`` inserts ``#git:home`` after a leading
    directive prefix, which splits ``%if::`` / ``%proc(...)::`` from the fence
    they own. Typed planning therefore expands first and lets later agent
    dispatch apply the default VCS tag to remaining agent prose.

    When a step splits into multiple typed units (by project axis or a
    project-split macro swarm), a bare ``%wait`` in the next step is rewritten
    to wait for every logical unit of that previous step instead of only its
    last unit.
    """
    from sase.agent.multi_prompt import parse_multi_prompt
    from sase.agent.multi_prompt_reference_directives import (
        has_bare_wait_directive,
        rewrite_bare_wait_directives_to_units,
    )
    from sase.agent.macro_swarm import expand_macro_swarms_with_metadata
    from sase.agent.plan_coder_bind import bind_plan_coders
    from sase.agent.project_axis import split_unit_by_project
    from sase.core.agent_launch_facade import filter_conditional_prompt_text
    from sase.project_aliases import canonicalize_project_aliases_in_prompt
    from sase.project_tags import (
        check_submitted_project_tags,
        reject_project_tag_clusters_after_macro_expansion,
    )
    from sase.macro.directives import (
        admission_only_directives,
        has_hold_directive,
        has_typed_launch_directive,
    )
    from sase.macro.processor import (
        LAUNCH_DEFERRED_MACRO_NAMES,
        process_macro_references,
        prompt_may_reference_macro,
    )

    check_submitted_project_tags(prompt)
    submitted = canonicalize_project_aliases_in_prompt(prompt)
    multi = parse_multi_prompt(submitted)
    expanded_records = expand_macro_swarms_with_metadata(
        multi.segments, multi.local_macros
    )
    # Dispatch later sees only the expanded text, so `#coder` is bound here.
    expanded_segments = bind_plan_coders(
        [record.prompt for record in expanded_records],
        multi.local_macros,
        submitted=prompt,
        may_join=False,
    ).segments
    entries: list[tuple[list[str], tuple[tuple[str, int], ...]]] = []
    for record, segment in zip(expanded_records, expanded_segments, strict=True):
        if "#" in segment and prompt_may_reference_macro(segment, multi.local_macros):
            segment = process_macro_references(
                segment,
                extra_macros=multi.local_macros or None,
                defer_macro_names=LAUNCH_DEFERRED_MACRO_NAMES,
            )
        reject_project_tag_clusters_after_macro_expansion(segment)
        filtered = filter_conditional_prompt_text(segment)
        if not filtered.strip():
            continue
        # Admission records one agent per unit, and a process runs in one
        # project, so a typed segment becomes one unit per project.
        pieces = (
            split_unit_by_project(filtered)
            if has_typed_launch_directive(filtered)
            else [filtered]
        )
        entries.append((pieces, record.project_split_path))

    flat_segments = [piece for pieces, _path in entries for piece in pieces]
    flat_prompt = "\n---\n".join(flat_segments)
    will_use_typed_plan = (
        any(has_typed_launch_directive(piece) for piece in flat_segments)
        or bool(admission_only_directives(flat_prompt))
        or has_hold_directive(flat_prompt)
    )
    if not will_use_typed_plan:
        return flat_prompt

    expanded: list[str] = []
    previous_unit_ids: list[str] = []
    split_group_unit_ids: dict[str, list[str]] = {}
    prev_split_path: tuple[tuple[str, int], ...] = ()
    unit_counter = 0
    for pieces, curr_split_path in entries:
        effective_prev_units = _effective_previous_unit_ids(
            previous_unit_ids=previous_unit_ids,
            split_group_unit_ids=split_group_unit_ids,
            prev_split_path=prev_split_path,
            curr_split_path=curr_split_path,
        )
        rewritten_pieces = [
            rewrite_bare_wait_directives_to_units(piece, effective_prev_units)
            if len(effective_prev_units) > 1 and has_bare_wait_directive(piece)
            else piece
            for piece in pieces
        ]
        step_unit_ids = [
            f"unit-{unit_counter + offset + 1}"
            for offset in range(len(rewritten_pieces))
        ]
        unit_counter += len(rewritten_pieces)
        expanded.extend(rewritten_pieces)
        previous_unit_ids = step_unit_ids
        for group_id, _branch in curr_split_path:
            split_group_unit_ids.setdefault(group_id, []).extend(step_unit_ids)
        prev_split_path = curr_split_path
    return "\n---\n".join(expanded)


def _effective_previous_unit_ids(
    *,
    previous_unit_ids: list[str],
    split_group_unit_ids: dict[str, list[str]],
    prev_split_path: tuple[tuple[str, int], ...],
    curr_split_path: tuple[tuple[str, int], ...],
) -> list[str]:
    if prev_split_path == curr_split_path:
        return list(previous_unit_ids)
    common = 0
    while (
        common < len(prev_split_path)
        and common < len(curr_split_path)
        and prev_split_path[common] == curr_split_path[common]
    ):
        common += 1
    if common < len(prev_split_path):
        exited_group = prev_split_path[common][0]
        if common < len(curr_split_path) and curr_split_path[common][0] == exited_group:
            return []
        return list(split_group_unit_ids.get(exited_group, ()))
    return list(previous_unit_ids)


def resolve_typed_launch_selected_project(expanded_prompt: str) -> str | None:
    """Return the canonical project for a typed plan, or ``None``.

    An explicit known ``#gh:`` / ``#git:`` ref wins over the current launch
    context. Implicit ``home`` never overrides that ref, and this helper does
    not invent workspace 0.
    """
    from sase.agent.launch_slots import selected_project_for_prompt

    return selected_project_for_prompt(expanded_prompt)


def typed_launch_project_display_name(selected_project: str | None) -> str | None:
    """Return the configured label for *selected_project*."""
    if not selected_project:
        return None
    from sase.project_display_names import project_display_name_for

    from sase.agent.launch_configured import launch_catalog

    for target in launch_catalog().targets:
        if target.key == selected_project and target.state == "not_set_up":
            return target.name
    return project_display_name_for(selected_project)


def needs_typed_admission(expanded_prompt: str, *, fans_out: bool) -> bool:
    """Return whether an approved request must launch through typed admission.

    Admission starts each segment as a launch of its own, once its waits
    resolve. That breaks a swarm, whose members share a clan and wait as
    visible agents, so a request goes there only for what the ordinary launcher
    cannot do: ``%if``, ``%proc``, ``%dispatch``, ``%wait(proc=...)``,
    ``%wait(unit=...)``, or arming a ``%hold`` before any agent starts.

    *fans_out* says whether some segment starts several agents. Admission holds
    one agent per segment, so a fan-out that also uses a directive the ordinary
    launcher ignores is refused: neither route can launch it as written.
    """
    from sase.macro.directives import (
        admission_only_directives,
        has_hold_directive,
        has_typed_launch_directive,
    )

    if has_typed_launch_directive(expanded_prompt):
        return True
    admission_only = admission_only_directives(expanded_prompt)
    if fans_out:
        if admission_only:
            raise LaunchRequestError(
                "invalid_request",
                "prompt",
                f"{' and '.join(admission_only)} cannot be combined with a "
                "segment that starts several agents, such as %{a | b} or "
                "%repeat; request one agent per `---` segment instead",
            )
        return False
    return bool(admission_only) or has_hold_directive(expanded_prompt)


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
