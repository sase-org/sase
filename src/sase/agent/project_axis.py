"""Split a prompt segment into one copy per project.

A *project axis* is a ``%{...}`` group at the start of a segment whose branches
are each exactly one workspace target, such as ``%{+bob-cli | +sase}``. It
normally stays in its segment and fans out with the other alternations, so its
agents share one base name and one predecessor. Some steps must instead happen
once per project: a macro swarm has to give every one of its agents the
project, a ``%repeat`` chain has to wait on its own project, and a typed unit
records a single agent. Those steps call the splitters here first.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from sase.agent._macro_swarm_parsing import (
    is_single_vcs_ref,
    split_leading_directive_prefix,
)
from sase.macro._exceptions import DirectiveError
from sase.macro.alt_inspect import AltGroup, alternations

if TYPE_CHECKING:
    from sase.core.agent_launch_wire import LaunchFanoutSlotWire

# Joins the alternations that vary together into one planner call. A private-use
# character, because the planner and ``str.strip`` both leave it alone.
_GROUP_MARK = "\ue001"


@dataclass(frozen=True)
class _ProjectAxis:
    """The alternations replaced together, and their text in each copy."""

    groups: tuple[AltGroup, ...]
    slots: tuple[LaunchFanoutSlotWire, ...]
    """One per copy; ``prompt`` is the project's workspace ref."""
    values: tuple[tuple[str, ...], ...]
    """One entry per copy, holding one text per group."""


def split_segment_by_project(segment: str) -> list[str] | None:
    """Return one copy of *segment* per project, or ``None`` without an axis.

    Each copy names its project directly, in branch order, and is otherwise
    unchanged, except that an explicit ``%id:audit`` becomes
    ``audit.<project>``.
    """
    axis = _find_project_axis(segment)
    if axis is None:
        return None

    copies: list[str] = []
    for values in axis.values:
        copy = segment
        for group, value in reversed(list(zip(axis.groups, values, strict=True))):
            copy = copy[: group.start] + value + copy[group.end :]
        copies.append(copy)
    return _name_copies(copies, axis.slots)


def split_unit_by_project(segment: str) -> list[str]:
    """Return *segment* once per project, rejecting an ambiguous bare wait."""
    copies = split_segment_by_project(segment)
    if copies is None:
        return [segment]
    for copy in copies:
        reject_previous_agent_reference(copy)
    return copies


def reject_previous_agent_reference(first_segment: str) -> None:
    """Raise if a project's *first_segment* refers to "the previous agent".

    Copies launch one after the other, so a bare ``%wait`` or ``#fork`` in the
    second project would bind to an agent of the first one.
    """
    from sase.agent.multi_prompt_references import (
        has_bare_resume_reference,
        has_bare_wait_directive,
    )

    if has_bare_wait_directive(first_segment):
        bare, named = "%wait", "%wait:<name>"
    elif has_bare_resume_reference(first_segment):
        bare, named = "#fork", "#fork:<name>"
    else:
        return
    raise DirectiveError(
        f"A bare `{bare}` is ambiguous here: this prompt runs once per project, "
        "so each later project would use the previous project's agent. "
        f"Name the agent instead: `{named}`"
    )


def _find_project_axis(segment: str) -> _ProjectAxis | None:
    for group in split_leading_directive_prefix(segment).alternations:
        if not all(_may_be_workspace_target(branch) for branch in group.branches):
            continue
        linked = _groups_sharing_branch_names(group, alternations(segment))
        axis = _plan_axis(segment, linked, linked.index(group))
        if axis is not None:
            return axis
    return None


def _may_be_workspace_target(branch: str) -> bool:
    """Cheaply rule out branches that cannot be workspace targets.

    Lets ordinary prompts skip the planner and the project catalog. A branch
    may carry a ``name=`` prefix or hold a nested alternation, so only its
    markers are checked.
    """
    return "+" in branch or "#" in branch


def _groups_sharing_branch_names(
    group: AltGroup,
    candidates: Sequence[AltGroup],
) -> tuple[AltGroup, ...]:
    """Return *group* plus every alternation that varies together with it.

    Alternations that repeat a branch name fan out as one axis, so picking a
    project also picks the matching branch of the others.
    """
    names = set(group.branch_names)
    linked = {group}
    while True:
        added = {
            candidate
            for candidate in candidates
            if candidate not in linked and names & candidate.branch_names
        }
        if not added:
            return tuple(sorted(linked, key=lambda alternation: alternation.start))
        linked |= added
        names.update(*(alternation.branch_names for alternation in added))


def _plan_axis(
    segment: str,
    groups: tuple[AltGroup, ...],
    project_index: int,
) -> _ProjectAxis | None:
    """Expand *groups* with the launch planner, which owns their grammar."""
    from sase.core.agent_launch_facade import plan_agent_launch_fanout
    from sase.project_aliases import canonicalize_project_aliases_in_prompt

    # Each group starts a line, where every alternation form is recognized.
    source = f"\n{_GROUP_MARK}\n".join(
        segment[group.start : group.end] for group in groups
    )
    plan = plan_agent_launch_fanout(source, launch_kind="alternatives")
    slots: list[LaunchFanoutSlotWire] = []
    all_values: list[tuple[str, ...]] = []
    for slot in plan.slots:
        values = [value.strip() for value in slot.prompt.split(_GROUP_MARK)]
        ref = values[project_index]
        if len(ref.split()) != 1:
            return None
        # Tags inside a swarm body have not been expanded yet. Later steps
        # only inherit the ``#<workflow>:<ref>`` form.
        ref = canonicalize_project_aliases_in_prompt(ref)
        if not is_single_vcs_ref(ref):
            return None
        values[project_index] = ref
        slots.append(replace(slot, prompt=ref))
        all_values.append(tuple(values))
    if len(slots) < 2:
        return None
    return _ProjectAxis(groups=groups, slots=tuple(slots), values=tuple(all_values))


def _name_copies(
    copies: list[str],
    slots: tuple[LaunchFanoutSlotWire, ...],
) -> list[str]:
    from sase.macro._directive_alt_naming import (
        append_explicit_name_suffix,
        project_slot_suffixes,
    )

    return [
        copy
        if suffix is None
        else append_explicit_name_suffix(copy, suffix, project_count=len(copies))
        for copy, suffix in zip(copies, project_slot_suffixes(list(slots)), strict=True)
    ]


__all__ = [
    "reject_previous_agent_reference",
    "split_segment_by_project",
    "split_unit_by_project",
]
