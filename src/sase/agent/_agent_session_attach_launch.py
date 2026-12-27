"""Launch-time agent-session attach context and environment handling."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import json
import os
from typing import Any, TYPE_CHECKING

from sase.agent import _agent_session_attach_candidates as _candidates
from sase.agent import _agent_session_attach_directives as _directives
from sase.agent import _agent_session_attach_resolution as _resolution
from sase.agent import _agent_session_attach_types as _types
from sase.agent.detached_child import agent_session_attach_env

if TYPE_CHECKING:
    from sase.agent.launch_executor_types import LaunchSpawnRequest

_AgentSessionAttachPlanResolver = Callable[..., _types.AgentSessionAttachLaunchPlan]


def prepare_agent_session_attach_launch(
    prompt: str,
    context: Any,
    extra_env: dict[str, str] | None,
    *,
    pending_agent_session_parents: list[_types.AgentSessionAttachSibling] | None = None,
    resolve_agent_session_attach_plan: _AgentSessionAttachPlanResolver | None = None,
) -> tuple[Any, dict[str, str] | None]:
    """Resolve agent-session attach metadata and return adjusted launch context/env."""

    directive = _directives.extract_agent_session_attach_directive(prompt)
    if directive is None:
        return context, extra_env

    # A trusted host-composed injection (direct approval coder, recovery)
    # arrives in extra_env with host_composed True for the same parent.
    # Preserve it across the fresh resolve so the child inherits instead
    # of resolving from its own prompt. Human launches carry no such env
    # and stay host_composed False.
    trusted_host_composed = False
    try:
        existing = load_agent_session_attach_plan_from_env(dict(extra_env or {}))
        trusted_host_composed = bool(existing is not None and existing.host_composed)
    except Exception:
        trusted_host_composed = False
    resolver = (
        resolve_agent_session_attach_plan
        or _resolution.resolve_agent_session_attach_plan
    )
    plan = resolver(
        directive,
        project_name=context.project_name,
        pending_agent_session_parents=pending_agent_session_parents,
    )
    if trusted_host_composed:
        from dataclasses import replace as _replace

        try:
            plan = _replace(plan, host_composed=True)
        except Exception:
            pass
    env = dict(extra_env or {})
    env.update(agent_session_attach_env(plan))
    if plan.sase_plan:
        env["SASE_PLAN"] = plan.sase_plan
    if plan.model_alias_overrides:
        from sase.llm_provider.launch_alias_overrides import (
            SASE_MODEL_ALIAS_OVERRIDES_ENV,
            encode_launch_alias_overrides,
        )

        env[SASE_MODEL_ALIAS_OVERRIDES_ENV] = encode_launch_alias_overrides(
            plan.model_alias_overrides
        )

    context_updates: dict[str, Any] = {}
    if plan.parent_cl_name:
        context_updates["cl_name"] = plan.parent_cl_name
        context_updates["history_sort_key"] = plan.parent_cl_name
    if plan.parent_is_running and not context.is_home_mode:
        context_updates["deferred_workspace"] = True
        context_updates["use_preallocated_workspace"] = False
        if plan.parent_workspace_dir:
            workspace_dir, workspace_num = _resolve_agent_session_attach_workspace_pair(
                context.project_name,
                plan.parent_workspace_dir,
                plan.parent_workspace_num,
            )
            context_updates["workspace_dir"] = workspace_dir
            env["SASE_AGENT_DEFERRED_TARGET_WORKSPACE_DIR"] = workspace_dir
            if workspace_num > 0:
                context_updates["workspace_num"] = workspace_num
                env["SASE_AGENT_DEFERRED_TARGET_WORKSPACE_NUM"] = str(workspace_num)
    elif plan.parent_workspace_dir and not context.is_home_mode:
        workspace_dir, workspace_num = _resolve_agent_session_attach_workspace_pair(
            context.project_name,
            plan.parent_workspace_dir,
            plan.parent_workspace_num,
        )
        context_updates.update(
            workspace_dir=workspace_dir,
            workspace_num=workspace_num,
            use_preallocated_workspace=True,
            deferred_workspace=False,
        )
    if context_updates:
        context = replace(context, **context_updates)
    return context, env


def _resolve_agent_session_attach_workspace_pair(
    project_name: str,
    workspace_dir: str,
    workspace_num: int | None,
) -> tuple[str, int]:
    """Repair an agent-session-attach ``(workspace_dir, workspace_num)`` pair.

    Enforces the corollary that ``workspace_num == 0`` may only ever be
    paired with the primary checkout (Phase `followup` of plan
    ``202608/workspace_claim_invariant.md``): a numbered directory arriving
    with a missing or zero number is repaired through the workspace
    registry. Raises ``AgentSessionAttachError`` when the pair cannot be made
    self-consistent, rather than silently launching an unclaimed occupant
    of a numbered checkout.
    """
    if workspace_num:
        return workspace_dir, workspace_num

    from sase.running_field import get_workspace_directory_for_num
    from sase.workspace_provider import resolve_consistent_workspace_pair

    try:
        primary_workspace_dir, _ = get_workspace_directory_for_num(
            0, project_name, clean=False
        )
    except (RuntimeError, OSError, ValueError) as exc:
        raise _types.AgentSessionAttachError(
            f"Agent session attach plan named workspace directory {workspace_dir!r} with no "
            "workspace number, and the primary checkout could not be resolved to "
            f"repair it: {exc}"
        ) from exc

    resolved = resolve_consistent_workspace_pair(
        primary_workspace_dir, workspace_dir, workspace_num
    )
    if resolved is None:
        raise _types.AgentSessionAttachError(
            f"Agent session attach plan named workspace directory {workspace_dir!r} with no "
            "workspace number, and the workspace registry does not recognize it as "
            "a managed checkout. Refusing to launch into a numbered workspace "
            "directory without a claim."
        )
    return resolved


def load_agent_session_attach_plan_from_env(
    env: dict[str, str] | None = None,
) -> _types.AgentSessionAttachLaunchPlan | None:
    from sase.agent.legacy_agent_family_syntax import agent_session_attach_env_value

    raw = agent_session_attach_env_value(env or os.environ)
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise _types.AgentSessionAttachError(
            "Invalid SASE_AGENT_SESSION_ATTACH payload"
        ) from exc
    if not isinstance(data, dict):
        raise _types.AgentSessionAttachError(
            "Invalid SASE_AGENT_SESSION_ATTACH payload"
        )
    agent_session_role = _attach_payload_value(data, "agent_session_role")
    if agent_session_role is None:
        raise KeyError("agent_session_role")
    return _types.AgentSessionAttachLaunchPlan(
        parent_arg=str(data["parent_arg"]),
        suffix_arg=str(data["suffix_arg"]),
        parent_name=str(data["parent_name"]),
        parent_base=str(data["parent_base"]),
        parent_timestamp=str(data["parent_timestamp"]),
        parent_artifacts_dir=str(data["parent_artifacts_dir"]),
        role_suffix=str(data["role_suffix"]),
        agent_name=str(data["agent_name"]),
        agent_session_role=str(agent_session_role),
        parent_agent_session_member_name=str(
            _attach_payload_value(data, "parent_agent_session_member_name")
            or data["parent_name"]
        ),
        parent_agent_session_role_suffix=str(
            _attach_payload_value(data, "parent_agent_session_role_suffix") or "--0"
        ),
        parent_needs_rename=bool(data.get("parent_needs_rename", False)),
        parent_project_name=str(data.get("parent_project_name") or ""),
        parent_is_running=bool(data.get("parent_is_running", False)),
        parent_cl_name=_str_or_none(data.get("parent_cl_name")),
        parent_agent_clan=_str_or_none(data.get("parent_agent_clan")),
        parent_agent_clan_generation=_str_or_none(
            data.get("parent_agent_clan_generation")
        ),
        parent_agent_clan_tribe=_str_or_none(data.get("parent_agent_clan_tribe")),
        parent_workspace_dir=_str_or_none(data.get("parent_workspace_dir")),
        parent_workspace_num=_int_or_none(data.get("parent_workspace_num")),
        sase_plan=_str_or_none(data.get("sase_plan")),
        model_alias_overrides=_string_mapping(data.get("model_alias_overrides")),
        host_composed=bool(data.get("host_composed", False)),
        predecessor_artifacts_dir=_str_or_none(data.get("predecessor_artifacts_dir")),
        predecessor_name=_str_or_none(data.get("predecessor_name")),
    )


# legacy agent-family spelling: attach payloads exported by a parent that was
# launched before the rename still carry these keys.
_LEGACY_ATTACH_PAYLOAD_KEYS = {
    "agent_session_role": "agent_family_role",
    "parent_agent_session_member_name": "parent_family_member_name",
    "parent_agent_session_role_suffix": "parent_family_role_suffix",
}


def _attach_payload_value(data: dict[str, Any], key: str) -> Any:
    """Read *key* from an attach payload, falling back to its legacy spelling."""
    value = data.get(key)
    if value is None:
        # legacy agent-family spelling
        value = data.get(_LEGACY_ATTACH_PAYLOAD_KEYS[key])
    return value


def build_agent_session_attach_sibling_from_spawn(
    request: LaunchSpawnRequest,
    name: str,
    *,
    agent_session_base_name: str | None = None,
    can_attach_parent: bool = True,
) -> _types.AgentSessionAttachSibling | None:
    """Return the in-batch sibling descriptor for a successful spawn request."""

    if not name or not request.project_name or not request.workspace_dir:
        return None

    from sase.core.agent_artifact_paths import canonical_agent_artifact_path
    from sase.plan_chain import agent_session_base

    artifact_timestamp = _candidates.artifacts_timestamp_from_launch_timestamp(
        request.timestamp
    )
    from sase.llm_provider.launch_alias_overrides import SASE_MODEL_ALIAS_OVERRIDES_ENV

    raw_overrides = (request.extra_env or {}).get(SASE_MODEL_ALIAS_OVERRIDES_ENV, "")
    from sase.agent.clan_membership import (
        CLAN_MEMBERSHIP_ENV,
        decode_clan_membership_plan,
    )

    raw_clan = (request.extra_env or {}).get(CLAN_MEMBERSHIP_ENV, "")
    clan_plan = decode_clan_membership_plan(raw_clan) if raw_clan else None
    agent_clan = None if clan_plan is None else clan_plan.clan_name
    base = (
        agent_session_base_name
        or agent_session_base(name, agent_clan=agent_clan)
        or name
    )
    return _types.AgentSessionAttachSibling(
        name=name,
        agent_session_base_name=base,
        timestamp=artifact_timestamp,
        artifact_dir=str(
            canonical_agent_artifact_path(
                request.project_name,
                "ace-run",
                artifact_timestamp,
            )
        ),
        project_name=request.project_name,
        cl_name=request.cl_name or None,
        workspace_dir=request.workspace_dir,
        workspace_num=request.workspace_num,
        can_attach_parent=can_attach_parent,
        agent_session_root_role_suffix=_prompt_agent_session_root_role_suffix(
            request.prompt
        ),
        agent_clan=agent_clan,
        agent_clan_generation=None if clan_plan is None else clan_plan.generation,
        agent_clan_tribe=None if clan_plan is None else clan_plan.tribe,
        model_alias_overrides=(
            _decode_model_alias_overrides(raw_overrides)
            if raw_overrides
            else _prompt_model_alias_overrides(request.prompt)
        ),
    )


def _decode_model_alias_overrides(raw: str) -> dict[str, str]:
    try:
        return _string_mapping(json.loads(raw))
    except json.JSONDecodeError:
        return {}


def _prompt_model_alias_overrides(prompt: str) -> dict[str, str]:
    try:
        from sase.macro.directives import extract_prompt_directives

        _, directives = extract_prompt_directives(prompt)
    except Exception:
        return {}
    return dict(directives.model_alias_overrides)


def _prompt_agent_session_root_role_suffix(prompt: str) -> str:
    try:
        from sase.macro.directives import extract_prompt_directives

        _, directives = extract_prompt_directives(prompt)
    except Exception:
        return "--0"
    from sase.agent._agent_session_promotion import (
        normalized_agent_session_root_role_suffix,
    )

    return normalized_agent_session_root_role_suffix(
        "--plan" if directives.auto_mode in {"plan", "tale", "epic"} else None
    )


def _string_mapping(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        key: item
        for key, item in value.items()
        if isinstance(key, str) and isinstance(item, str) and key and item
    }


def _str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _int_or_none(value: object) -> int | None:
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value:
        try:
            return int(value)
        except ValueError:
            return None
    return None


__all__ = [
    "build_agent_session_attach_sibling_from_spawn",
    "load_agent_session_attach_plan_from_env",
    "prepare_agent_session_attach_launch",
    "_int_or_none",
    "_str_or_none",
]
