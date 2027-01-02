"""Shared helpers for agent wait and fork actions."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sase.ace.tui.agent_completion import (
    AgentCompletionCandidate,
    agent_prompt_name,
    build_agent_completion_candidates,
)
from sase.plan_chain import agent_session_role_for_suffix

from ...models.agent_status import is_failed_agent_status, is_resumable_done_status
from ._fork_scope import (
    AgentPromptTargetScope,
    agent_prompt_target_scope,
    clan_prompt_target_scope,
    proc_prompt_target_scope,
    resolve_vcs_tag,
    tribe_prompt_target_scope,
)

if TYPE_CHECKING:
    from sase.macro.directive_edit import PromptWaitDirective

    from ...models import Agent
    from ...modals import WaitAgentCandidate, WaitModalResult

TabName = Literal["artifacts", "agents", "services"]

# Post-plan handoff statuses where forking should pick up the coder
# follow-up's chat rather than the planner's. Symmetric with the
# DISMISSABLE_STATUSES set used by other consumers.
_PLAN_HANDOFF_DONE_STATUSES: frozenset[str] = frozenset({"PLAN DONE", "TALE DONE"})


def is_coder_followup_suffix(suffix: str | None) -> bool:
    """Return True for the coder follow-up suffix."""
    return agent_session_role_for_suffix(suffix) == "code"


def is_agent_session_root(agent: Agent) -> bool:
    return not agent.is_workflow_child and (
        agent.plan_chain_root or agent.agent_session_role == "root"
    )


def action_agent_prompt_name(agent: Agent) -> str | None:
    """Return the name wait/fork/copy prompts should use for a row."""
    return agent_prompt_name(agent)


def _capacity_label(result: WaitModalResult) -> str | None:
    """Return the user-facing capacity budget label for a wait result."""
    if result.capacity is not None:
        return str(result.capacity)
    if result.capacity_multiplier is not None:
        from sase.macro.queue_directive import format_queue_capacity_multiplier

        formatted = format_queue_capacity_multiplier(result.capacity_multiplier)
        return formatted if formatted is not None else str(result.capacity_multiplier)
    return None


def wait_spec_label(result: WaitModalResult) -> str:
    """Build a user-facing label for a wait spec."""
    dependency_parts: list[str] = []
    if result.agents:
        dependency_parts.append(", ".join(result.agents))
    if result.beads:
        dependency_parts.append("beads " + ", ".join(result.beads))
    if result.hoods:
        dependency_parts.append("hoods " + ", ".join(result.hoods))
    capacity_label = _capacity_label(result)
    if dependency_parts:
        label = f"waiting for {' and '.join(dependency_parts)}"
        if result.time_token:
            label = f"{label}, then {result.time_token}"
    elif result.time_token:
        label = f"waiting until {result.time_token}"
    elif capacity_label is not None:
        label = f"waiting with capacity budget {capacity_label}"
    elif result.priority is not None:
        label = f"waiting with priority {result.priority}"
    else:
        return "running now"
    if capacity_label is not None and (
        result.agents or result.beads or result.hoods or result.time_token
    ):
        label = f"{label}, with capacity budget {capacity_label}"
    if result.priority is not None and (
        result.agents
        or result.beads
        or result.hoods
        or result.time_token
        or capacity_label is not None
    ):
        label = f"{label}, priority {result.priority}"
    return label


def result_has_wait_spec(result: WaitModalResult) -> bool:
    """Return whether the result contains a wait dependency or time floor."""
    return bool(
        result.agents
        or result.beads
        or result.time_token
        or result.capacity is not None
        or result.capacity_multiplier is not None
        or result.priority is not None
    )


def urgency_payload(result: WaitModalResult) -> dict[str, dict[str, object]]:
    """Return the part of a directive payload that saves the picked level.

    A picked level replaces a typed limit and priority, unless the same edit typed
    new ones.
    """
    if not result.update_urgency:
        return {}
    picked = result.urgency is not None
    return {
        "urgency": {
            "level": result.urgency,
            "clear_capacity": picked
            and result.capacity is None
            and result.capacity_multiplier is None,
            "clear_priority": picked and result.priority is None,
        }
    }


def set_row_urgency(agent: Agent, result: WaitModalResult) -> None:
    """Show the picked level on *agent*'s row until its files are read again."""
    if not result.update_urgency:
        return
    from sase.core.runner_slots.urgency import URGENCY_TYPED

    agent.urgency_level = result.urgency
    agent.urgency_source = (
        None if result.urgency is None else agent.urgency_source or URGENCY_TYPED
    )
    if result.urgency is not None and agent.queue_capacity_urgency is not None:
        agent.queue_capacity_urgency = result.urgency


def _derived_added_bead_ids(agent: object | None) -> frozenset[str]:
    """Return bead IDs a follow promotion derived for *agent*, if any."""
    if agent is None:
        return frozenset()
    try:
        from sase.core.wait_epic_follow_view import epic_follow_views
    except ImportError:  # pragma: no cover - core always present in sase.
        return frozenset()
    try:
        views = epic_follow_views(agent)
    except Exception:  # noqa: BLE001 - best-effort filtering only.
        return frozenset()
    return frozenset(bead_id for view in views for bead_id in view.added_bead_ids)


def authored_result_beads(
    result: WaitModalResult,
    agent: object | None = None,
) -> tuple[str, ...]:
    """Return *result* beads minus beads a follow promotion derived.

    The wait modal prefills with authored beads only, but a typed or
    re-added derived bead must never be written back into authored
    ``%wait`` text or relaunch rewrites.
    """
    derived = _derived_added_bead_ids(agent)
    if not derived:
        return tuple(result.beads)
    return tuple(bead for bead in result.beads if bead not in derived)


def preserved_turn_target_agents(
    agent: object | None,
    wait_names: Sequence[str],
) -> tuple[str, ...]:
    """Return wait names that already use ``target=turn`` and should stay pinned.

    Used as a backup when a modal result has no authored ``turn_agents``.
    Names come from the authored prompt first, then from persisted
    ``wait_for_artifacts`` records whose ``requested`` or ``name`` is still
    in *wait_names*.
    """
    if agent is None or not wait_names:
        return ()
    wait_set = set(wait_names)
    found: dict[str, None] = {}
    prompt: str | None = None
    getter = getattr(agent, "get_raw_prompt_content", None)
    if callable(getter):
        try:
            raw = getter()
        except Exception:  # noqa: BLE001 - best-effort prompt read.
            raw = None
        if isinstance(raw, str) and raw:
            prompt = raw
    if prompt is None:
        for attr in ("raw_prompt", "prompt"):
            value = getattr(agent, attr, None)
            if isinstance(value, str) and value:
                prompt = value
                break
    if prompt:
        try:
            from sase.macro.directives import extract_prompt_directives

            _, directives = extract_prompt_directives(prompt)
        except Exception:  # noqa: BLE001 - skip unparseable prompts.
            directives = None
        if directives is not None:
            for name, target in dict(directives.wait_targets).items():
                if target == "turn" and name in wait_set:
                    found.setdefault(name, None)
    records = getattr(agent, "wait_for_artifacts", None)
    if isinstance(records, list):
        for record in records:
            if not isinstance(record, dict) or record.get("target") != "turn":
                continue
            requested = record.get("requested")
            record_name = record.get("name")
            if isinstance(requested, str) and requested in wait_set:
                found.setdefault(requested, None)
            elif isinstance(record_name, str) and record_name in wait_set:
                found.setdefault(record_name, None)
    return tuple(name for name in wait_names if name in found)


def prompt_wait_spec(
    result: WaitModalResult,
    agent: object | None = None,
) -> PromptWaitDirective | None:
    """Convert a modal result to a prompt directive edit payload."""
    if not result_has_wait_spec(result):
        return None
    from sase.macro.directive_edit import PromptWaitDirective

    authored_turns = getattr(result, "turn_agents", None)
    if authored_turns is not None:
        wait_set = set(result.agents)
        turn_target_agents = tuple(name for name in authored_turns if name in wait_set)
    else:
        turn_target_agents = preserved_turn_target_agents(agent, result.agents)
    turn_set = set(turn_target_agents)
    follow = result.epic_follow_agents
    if follow is not None:
        follow = tuple(name for name in follow if name not in turn_set)
    return PromptWaitDirective(
        agents=tuple(result.agents),
        time_token=result.time_token,
        capacity=result.capacity,
        priority=result.priority,
        beads=authored_result_beads(result, agent),
        hoods=tuple(result.hoods),
        capacity_multiplier=result.capacity_multiplier,
        epic_follow_agents=follow,
        turn_target_agents=turn_target_agents,
        clear_capacity=result.update_urgency and result.urgency is not None,
        clear_priority=result.priority is None
        and (
            result.update_priority
            or (result.update_urgency and result.urgency is not None)
        ),
    )


def wait_candidate_from_completion(
    candidate: AgentCompletionCandidate,
) -> WaitAgentCandidate:
    """Convert a shared completion candidate to the wait modal row shape."""
    from ...modals import WaitAgentCandidate

    return WaitAgentCandidate(
        wait_name=candidate.name,
        label=candidate.label,
        status=candidate.status,
        runtime=candidate.runtime,
        model=candidate.model,
        start_time=candidate.start_time,
        duration=candidate.duration,
        role=candidate.role,
        tribe=candidate.tribe,
        vcs_workflow=candidate.vcs_workflow,
        prompt_snippet=candidate.prompt_snippet,
    )


def wait_bead_project_key(agent: Agent) -> str | None:
    """Return the project key whose bead store gates *agent*'s waits."""
    project_file = agent.project_file
    if not project_file:
        return None
    project_key = Path(project_file).parent.name
    return project_key or None


def wait_own_bead_ids(agent: Agent) -> frozenset[str]:
    """Return the bead IDs *agent* exists to close, which can never gate it."""
    return frozenset(
        bead_id for bead_id in (agent.epic_bead_id, agent.phase_bead_id) if bead_id
    )


def wait_modal_candidates(
    selected_agent: Agent,
    visible_agents: list[Agent],
) -> list[WaitAgentCandidate]:
    """Return wait candidates from visible rows, excluding self and unnamed rows."""
    return [
        wait_candidate_from_completion(candidate)
        for candidate in build_agent_completion_candidates(
            visible_agents,
            exclude_identity=selected_agent.identity,
        )
        if candidate.kind in {"agent", "session"}
    ]


def resolve_agent_vcs_tag(
    agent: Agent,
    name: str,
    agents: Sequence[Agent] | None = None,
) -> str | None:
    """Resolve one agent's display-ready smart VCS launch tag."""
    return resolve_vcs_tag(agent, name, agents or ())


def fork_panel_keys(owner: Any) -> list[str | None]:
    """Return the cached effective panel key for every loaded agent."""
    index_resolver = getattr(owner, "_agent_panel_index", None)
    if callable(index_resolver):
        try:
            keys = list(index_resolver().keys_per_agent)
            if len(keys) == len(owner._agents):
                return keys
        except Exception:
            pass
    key_resolver = getattr(owner, "_panel_keys_per_agent", None)
    if callable(key_resolver):
        try:
            keys = list(key_resolver())
            if len(keys) == len(owner._agents):
                return keys
        except Exception:
            pass

    from ...models.agent_panels import panel_key_per_agent

    return panel_key_per_agent(owner._agents)


def resolve_agent_prompt_target_scope(
    owner: Any,
    *,
    action: Literal["fork", "wait"],
) -> tuple[AgentPromptTargetScope | None, str | None]:
    """Resolve the current selection into a reusable prompt target scope."""
    panel_resolver = getattr(owner, "_resolve_focused_panel", None)
    focus = panel_resolver() if callable(panel_resolver) else None
    if focus is not None:
        panel_key = getattr(focus, "panel_key", None)
        from ...models.agent_panels import is_reserved_default_panel

        if is_reserved_default_panel(panel_key):
            if action == "fork":
                return None, "The reserved @default panel cannot be forked"
            return None, "The reserved @default panel cannot be used as a wait target"
        scope = tribe_prompt_target_scope(
            panel_key,
            owner._agents,
            fork_panel_keys(owner),
        )
        if scope is None:
            return None, f"Tribe '@{panel_key}' has no agents"
        return scope, None

    if getattr(owner, "_current_group_key", None) is not None:
        return None, "No agent, clan, or tribe selected"

    agent = owner._get_selected_agent()
    if agent is None:
        return None, "No agent, clan, or tribe selected"

    if agent.is_clan_container:
        scope = clan_prompt_target_scope(agent, owner._agents)
        if scope is None:
            label = agent.agent_clan or agent.display_name
            return None, f"Clan '{label}' has no agents"
        return scope, None

    if agent.is_named_proc or agent.is_monitor:
        # A named proc is a `#fork` source only. An ordinary `%wait` resolves
        # agent/session/clan/tribe artifacts and has no proc branch, so offering
        # one here would hand the user a dependency that can never release.
        if action != "fork":
            return None, "A named proc can be forked but not used as a wait target"
        proc_id = agent.proc_id if agent.is_named_proc else agent.monitor_id
        if not proc_id:
            return None, "No proc ID found"
        label = action_agent_prompt_name(agent) or proc_id
        return (
            proc_prompt_target_scope(
                agent,
                proc_id,
                label=label,
                history_fallback=action,
            ),
            None,
        )

    if not agent.is_agent_entry:
        return None, "No agent, clan, or tribe selected"

    from ._core import DISMISSABLE_STATUSES

    prompt_name = action_agent_prompt_name(agent)
    if action == "wait":
        if not prompt_name:
            return None, "No agent name found"
        return (
            agent_prompt_target_scope(
                agent,
                prompt_name,
                history_fallback="wait",
            ),
            None,
        )

    if (
        agent.status not in DISMISSABLE_STATUSES
        and not is_failed_agent_status(agent.status)
        and prompt_name
    ):
        return (
            agent_prompt_target_scope(
                agent,
                prompt_name,
                history_fallback="fork",
            ),
            None,
        )

    if agent.status in _PLAN_HANDOFF_DONE_STATUSES and not is_agent_session_root(agent):
        coder = next(
            (
                followup
                for followup in agent.followup_agents
                if is_coder_followup_suffix(followup.role_suffix)
            ),
            None,
        )
        if coder and coder.agent_name:
            return (
                agent_prompt_target_scope(
                    agent,
                    coder.agent_name,
                    vcs_prompt_name=coder.agent_name,
                    history_fallback="fork",
                ),
                None,
            )

    if is_failed_agent_status(agent.status):
        if not prompt_name:
            return None, "No agent name found"
        return (
            agent_prompt_target_scope(
                agent,
                prompt_name,
                history_fallback="fork",
            ),
            None,
        )

    if agent.status in DISMISSABLE_STATUSES and not is_resumable_done_status(
        agent.status
    ):
        return None, f"Cannot fork a {agent.status} agent"
    if not is_resumable_done_status(agent.status):
        return None, "Agent not finished yet"
    if not prompt_name:
        return None, "No agent name found"
    return (
        agent_prompt_target_scope(
            agent,
            prompt_name,
            history_fallback="fork",
        ),
        None,
    )


def resolve_agent_fork_scope(
    owner: Any,
) -> tuple[AgentPromptTargetScope | None, str | None]:
    """Compatibility wrapper for resolving a fork target."""
    return resolve_agent_prompt_target_scope(owner, action="fork")
