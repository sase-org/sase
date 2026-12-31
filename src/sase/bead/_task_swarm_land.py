"""Add a land agent to a task swarm, and find which steps ask for a plan."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from sase.bead._task_swarm_references import shown_model
from sase.bead._task_swarm_refusals import SwarmRefused, refuse_directives
from sase.bead.macros import BeadMacroNotFoundError, resolve_land_task_macro
from sase.bead.task_swarm_types import LAND_AGENT_NAME, PlannedSwarmAgent
from sase.core.agent_launch_wire import LaunchFanoutSlotWire
from sase.macro._exceptions import MacroError
from sase.macro.sase_block import analyze_sase_block

#: Kept as calls while a step's macros expand, so the planner still sees them.
#: The analyzer decides what a planning macro is.
PLANNING_MACROS = frozenset({"plan", "tale", "epic", "if_so_plan"})


def take_plan_calls(
    slots: Sequence[LaunchFanoutSlotWire], texts: Sequence[str]
) -> tuple[list[LaunchFanoutSlotWire], list[str], str]:
    """Return a step without its planning call when it forks, and that call.

    One agent keeps its own call. A fork's belongs to the agent that compares the
    variants, so that a person approves one plan and not one per variant.
    """
    calls = {_plan_calls(text) for text in texts}
    if len(calls) > 1:
        raise SwarmRefused("plan_branch")
    call = " ".join(calls.pop())
    if not call or len(slots) == 1:
        return list(slots), list(texts), call
    stripped = [_without_plan_calls(text) for text in texts]
    return (
        [
            # A call that only an expanded macro shows can't be cut from the
            # authored text.
            replace(
                slot,
                prompt=_without_plan_calls(slot.prompt)
                if _plan_calls(slot.prompt) == _plan_calls(text)
                else bare,
            )
            for slot, text, bare in zip(slots, texts, stripped, strict=True)
        ],
        stripped,
        call,
    )


def _plan_calls(text: str) -> tuple[str, ...]:
    return tuple(text[start:end] for start, end in _plan_call_spans(text))


def _without_plan_calls(text: str) -> str:
    for start, end in reversed(_plan_call_spans(text)):
        text = text[:start] + text[end:]
    return text.strip()


def _plan_call_spans(text: str) -> list[tuple[int, int]]:
    if "#" not in text:
        return []
    analysis = analyze_sase_block(text, include_macros=False, allow_swarms=True)
    return sorted((call.start, call.end) for call in analysis.planning_markers)


def plan_land_agent(
    *, bead_id: str, project: str, step: int, loose_ends: Sequence[str], plan_call: str
) -> tuple[PlannedSwarmAgent, bool]:
    """Return the agent that combines *loose_ends*, and whether it plans first."""
    from sase.agent.multi_prompt import split_segments_protecting_fences
    from sase.agent.names import fork_agent_names
    from sase.agent.multi_prompt_reference_resume import has_bare_resume_reference
    from sase.macro.directives import (
        extract_prompt_directives,
        has_alt_directive,
        has_model_directive,
    )
    from sase.macro.loader import get_all_macros
    from sase.macro.processor import (
        LAUNCH_DEFERRED_MACRO_NAMES,
        process_macro_references_with_catalog,
    )

    try:
        macro = resolve_land_task_macro(project=project)
    except (BeadMacroNotFoundError, ValueError) as exc:
        # The error names macros and the tag, never the task.
        raise SwarmRefused(
            "land_macro",
            str(exc),
            message=f"{exc} You can also add a last step with `%wait`.",
        ) from exc
    call = f"#{macro.name}:{bead_id}"
    try:
        text = process_macro_references_with_catalog(
            call,
            get_all_macros(project=project),
            preserve_segment_separators=True,
            defer_macro_names=LAUNCH_DEFERRED_MACRO_NAMES | PLANNING_MACROS,
            raise_on_error=True,
        )
        if (
            len(split_segments_protecting_fences(text)) != 1
            or has_alt_directive(text)
            or has_bare_resume_reference(text)
            or fork_agent_names(text)
        ):
            raise SwarmRefused("land_macro", call)
        _, directives = extract_prompt_directives(text)
    except (MacroError, ValueError) as exc:
        raise SwarmRefused("land_macro", str(exc)) from exc
    refuse_directives(directives)
    if directives.name or directives.wait:
        raise SwarmRefused("land_macro", call)
    macro_plans = bool(_plan_calls(text))
    lines = [f"%wait({', '.join(loose_ends)})", call]
    if plan_call and not macro_plans:
        lines.insert(1, plan_call)
    return (
        PlannedSwarmAgent(
            name=LAND_AGENT_NAME,
            full_name=f"{bead_id}.{LAND_AGENT_NAME}",
            step=step,
            model=shown_model(directives),
            effort_only=bool(
                directives.reasoning_effort and not has_model_directive(text)
            ),
            waits_for=tuple(loose_ends),
            prompt="\n".join(lines),
        ),
        bool(plan_call) or macro_plans,
    )


__all__ = ["PLANNING_MACROS", "plan_land_agent", "take_plan_calls"]
