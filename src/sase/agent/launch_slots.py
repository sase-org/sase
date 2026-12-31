"""List the agents a prompt will start, without starting any.

:func:`plan_launch_slots` takes the launcher's own steps in the same order, so
its count is the number of agents a launch starts:

1. Expand macro swarms, which also splits a prompt by project where a swarm
   needs it.
2. A prompt with one segment may repeat: each project gets its own ``%repeat``
   chain. Like the launcher, a ``%repeat`` in a prompt with several segments
   does not multiply anything.
3. Fan each segment out by its ``%{...}`` alternations.

A prompt with ``%if`` or ``%proc`` goes through typed admission instead, which
starts one unit per segment.

Planning has no side effects: it runs no ``$(command)``, reserves no name or
workspace, and enables no project. It still reads catalogs from disk, so UI
code must call it from a worker.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

from sase.macro._exceptions import DirectiveError
from sase.macro.read_only import read_only_expansion

if TYPE_CHECKING:
    from sase.core.agent_launch_wire import (
        AgentUnitWire,
        LaunchFanoutPlanWire,
        LaunchFanoutSlotWire,
    )
    from sase.agent.launch_guard import LaunchUnitInput
    from sase.macro.models import Macro
    from sase.project_tags import ProjectTagCatalog, ProjectTagTarget

# Far above any real launch. Keeps a typo such as ``%r:4000000`` from filling
# memory while a prompt is only being planned.
_MAX_PLANNED_SLOTS = 1000


@dataclass(frozen=True, slots=True)
class _LaunchSlot:
    """One agent, or one ``%proc`` process, that a launch will start."""

    fanout: LaunchFanoutSlotWire
    is_proc: bool = False
    workspace_ref: str | None = None
    """The ``#<workflow>:<ref>`` it launches in; ``None`` if a process names none."""
    project: ProjectTagTarget | None = None
    """The project *workspace_ref* names; ``None`` for a Patch or unknown ref."""
    model: str | None = None
    """The model its prompt names; ``None`` when it uses the default."""

    @property
    def prompt(self) -> str:
        """The final prompt, as far as it is known before launch."""
        return self.fanout.prompt

    @property
    def workspace_label(self) -> str | None:
        """``+<project>``, else the workspace ref as planned."""
        if self.project is not None:
            return f"+{self.project.name}"
        return self.workspace_ref


@dataclass(frozen=True, slots=True)
class LaunchSlotPlan:
    """Everything one prompt will start, in launch order."""

    launch_kind: str
    slots: tuple[_LaunchSlot, ...]
    exact: bool = True
    """``False`` when the output of a ``$(command)`` could start more agents.

    The plan then lists the least that will start.
    """
    units: tuple[LaunchUnitInput, ...] = ()
    """The expanded segments *slots* came from; empty for a typed prompt.

    Launching these instead of the prompt starts what was planned, even if a
    macro changed in the meantime. Also empty when a ``#coder`` was tied to its
    plan: who has the plan's bead must be settled when the launch happens.
    """

    @property
    def agent_count(self) -> int:
        return sum(not slot.is_proc for slot in self.slots)

    @property
    def proc_count(self) -> int:
        return sum(slot.is_proc for slot in self.slots)

    @property
    def workspaces(self) -> tuple[str, ...]:
        """The distinct workspace labels, in launch order."""
        return tuple(
            dict.fromkeys(
                slot.workspace_label
                for slot in self.slots
                if slot.workspace_label is not None
            )
        )

    @property
    def models(self) -> tuple[str, ...]:
        """The distinct models agents name, in launch order."""
        return tuple(
            dict.fromkeys(slot.model for slot in self.slots if slot.model is not None)
        )

    def fanout_plan(self) -> LaunchFanoutPlanWire:
        """Return the plan as the wire record launch previews are built from."""
        from sase.core.agent_launch_facade import plan_fake_fanout

        return replace(
            plan_fake_fanout(self.launch_kind, []),
            slots=[
                replace(slot.fanout, slot_index=index)
                for index, slot in enumerate(self.slots)
            ],
        )


def plan_launch_slots(
    prompt: str, *, approval: bool = False, project: str | None = None
) -> LaunchSlotPlan:
    """Return what launching *prompt* will start.

    *approval* plans a LaunchApproval request. Those also use typed admission
    when only a macro brings in the ``%if`` or ``%proc``.

    *project* supplies the macros of segments that name no project; it defaults
    to the current directory's project, as in a launch.

    Raises the error the launch itself would stop on, such as an unknown
    project tag, a repeated directive, or a macro called with bad arguments.
    """
    from sase.project_tags import check_submitted_project_tags

    check_submitted_project_tags(prompt)
    with read_only_expansion() as expansion:
        typed = (
            _expand_typed_prompt(prompt)
            if approval or "%if" in prompt or "%proc" in prompt
            else None
        )
        units: tuple[LaunchUnitInput, ...] = ()
        if typed is None:
            expanded = _expand_units(prompt, project=project)
            kind, slots = _agent_slots(expanded)
            if not expanded.binds_plan:
                units = expanded.units
        else:
            kind, slots = _typed_slots(typed)
        located = _locate_slots(slots)
    return LaunchSlotPlan(
        launch_kind=kind,
        slots=located,
        exact=expansion.skipped_commands == 0,
        units=units,
    )


def plan_segment_slots(
    segment: str,
    *,
    sole: bool,
    local_macros: dict[str, Macro] | None = None,
) -> list[LaunchFanoutSlotWire]:
    """Return the agents one swarm-expanded *segment* starts.

    *sole* says whether it is the prompt's only segment. The launcher repeats
    only those, and does not look inside local macros for their alternations.
    """
    from sase.agent.project_axis import split_unit_by_project
    from sase.agent.repeat_launcher import plan_repeat_slots

    if not sole:
        return _fan_out(segment, kind="multi_prompt", local_macros=local_macros)

    if not plan_repeat_slots(segment, max_slots=_MAX_PLANNED_SLOTS):
        return _fan_out(segment, kind="single")

    slots: list[LaunchFanoutSlotWire] = []
    for chain in split_unit_by_project(segment):
        for round_slot in plan_repeat_slots(chain, max_slots=_MAX_PLANNED_SLOTS):
            # The launcher launches every round as a prompt of its own.
            slots.extend(
                replace(
                    variant,
                    launch_kind=round_slot.launch_kind,
                    repeat_name=round_slot.repeat_name,
                    bead_id=round_slot.bead_id,
                    wait_for_previous=round_slot.wait_for_previous,
                )
                for variant in _fan_out(round_slot.prompt, kind="single")
            )
            _check_size(slots)
    return slots


@dataclass(frozen=True, slots=True)
class _ExpandedUnits:
    """A prompt's segments after swarm expansion, and its local macros."""

    units: tuple[LaunchUnitInput, ...]
    local_macros: dict[str, Macro]
    binds_plan: bool


def _expand_units(prompt: str, *, project: str | None = None) -> _ExpandedUnits:
    from sase.agent.launch_guard import LaunchUnitInput
    from sase.agent.macro_swarm import expand_macro_swarms_with_metadata
    from sase.agent.multi_prompt import parse_multi_prompt
    from sase.project_aliases import canonicalize_project_aliases_in_prompt

    from sase.agent.launch_workspace_prompts import expand_workspace_macros
    from sase.agent.plan_coder_bind import bind_plan_coders

    multi = parse_multi_prompt(canonicalize_project_aliases_in_prompt(prompt))
    records = expand_macro_swarms_with_metadata(
        multi.segments, multi.local_macros, project=project
    )
    coders = bind_plan_coders(
        [record.prompt for record in records], multi.local_macros, submitted=prompt
    )
    units = tuple(
        LaunchUnitInput(
            prompt=expand_workspace_macros(segment, multi.local_macros),
            template_group=record.template_group,
            swarm_macros=record.swarm_macros,
        )
        for record, segment in zip(records, coders.segments, strict=True)
    )
    return _ExpandedUnits(units, multi.local_macros, bool(coders.bound))


def _agent_slots(expanded: _ExpandedUnits) -> tuple[str, list[_LaunchSlot]]:
    from sase.macro._parsing import (
        normalize_default_vcs_workflow,
        normalize_default_vcs_workflow_segment,
    )

    units = expanded.units
    sole = len(units) == 1
    normalize = (
        normalize_default_vcs_workflow
        if sole
        else normalize_default_vcs_workflow_segment
    )
    slots: list[LaunchFanoutSlotWire] = []
    for unit in units:
        slots.extend(
            plan_segment_slots(
                normalize(unit.prompt),
                sole=sole,
                local_macros=expanded.local_macros,
            )
        )
        _check_size(slots)
    kind = slots[0].launch_kind if sole and slots else "multi_prompt"
    return kind, [_LaunchSlot(slot) for slot in slots]


def _fan_out(
    segment: str,
    *,
    kind: str,
    local_macros: dict[str, Macro] | None = None,
) -> list[LaunchFanoutSlotWire]:
    from sase.agent.multi_prompt_launch_plan import plan_segment_fanout
    from sase.agent.multi_prompt_macros import local_macros_for_segment

    plan, is_fanout = plan_segment_fanout(
        segment,
        segment_local_macros=local_macros_for_segment(segment, local_macros or {}),
        preplanned_fanout_plan=None,
    )
    if is_fanout:
        return list(plan.slots)
    return [replace(slot, launch_kind=kind) for slot in plan.slots]


def _expand_typed_prompt(prompt: str) -> str | None:
    """Expand *prompt* for typed admission, or ``None`` if it needs none."""
    from sase.agent.launch_request_planning import expand_prompt_for_typed_launch
    from sase.macro.directives import has_typed_launch_directive

    expanded = expand_prompt_for_typed_launch(prompt)
    return expanded if has_typed_launch_directive(expanded) else None


def _typed_slots(expanded: str) -> tuple[str, list[_LaunchSlot]]:
    from sase.agent.launch_request_planning import prepare_typed_launch_plan
    from sase.agent.multi_prompt import split_segments_protecting_fences
    from sase.core.agent_launch_facade import plan_fake_fanout
    from sase.core.agent_launch_wire import AgentUnitWire, launch_plan_from_dict

    plan = launch_plan_from_dict(
        prepare_typed_launch_plan(
            expanded, selected_project=selected_project_for_prompt(expanded)
        )
    )
    segments = split_segments_protecting_fences(expanded)
    sources = plan_fake_fanout("multi_prompt", segments).slots
    slots: list[_LaunchSlot] = []
    for unit, source in zip(plan.units, sources, strict=True):
        if not isinstance(unit.payload, AgentUnitWire):
            slots.append(_LaunchSlot(source, is_proc=True))
            continue
        started = _unit_agents(unit.payload)
        # The typed text also shows the unit's condition, which dispatch drops.
        slots.extend(
            [_LaunchSlot(source)]
            if len(started) == 1
            else [_LaunchSlot(slot) for slot in started]
        )
    return "multi_prompt", slots


def _unit_agents(unit: AgentUnitWire) -> list[LaunchFanoutSlotWire]:
    from sase.core.agent_launch_facade import agent_unit_dispatch_prompt

    _kind, slots = _agent_slots(_expand_units(agent_unit_dispatch_prompt(unit)))
    return [slot.fanout for slot in slots]


def selected_project_for_prompt(expanded: str) -> str | None:
    """Return the project typed units default to, without enabling it."""
    from sase.main.utils import ensure_project_file_and_get_workspace_num

    locator = _Locator()
    project = locator.project(locator.workspace_ref(expanded, is_proc=True))
    if project is not None and project.key != "home":
        return project.key
    # Generic refs can name a known workspace even without the provider plugin.
    from sase.agent.launch_cwd_common import resolve_known_project_vcs_launch_ref

    known = resolve_known_project_vcs_launch_ref(expanded)
    if known is not None:
        return known.ref
    project_file, _workspace_num, project_name = (
        ensure_project_file_and_get_workspace_num(create_missing=False)
    )
    if project_file is None or not project_name or project_name == "home":
        return None
    return project_name


def _locate_slots(slots: Sequence[_LaunchSlot]) -> tuple[_LaunchSlot, ...]:
    """Attach the project and model each slot's own prompt names."""
    from sase.macro._directive_alt_naming import fanout_slot_model

    locator = _Locator()
    return tuple(
        replace(
            slot,
            workspace_ref=ref,
            project=locator.project(ref),
            model=fanout_slot_model(slot.fanout),
        )
        for slot in slots
        for ref in (locator.workspace_ref(slot.prompt, is_proc=slot.is_proc),)
    )


class _Locator:
    """Find the project a planned prompt launches in, loading one catalog."""

    def __init__(self) -> None:
        self._catalog: ProjectTagCatalog | None = None
        self._loaded = False

    def workspace_ref(self, prompt: str, *, is_proc: bool = False) -> str | None:
        """Return the ref *prompt* launches in; an agent without one starts in home."""
        from sase.macro._directive_alt_project import leading_vcs_tag
        from sase.macro._parsing import DEFAULT_VCS_WORKFLOW_PREFIX

        tag = leading_vcs_tag(prompt)
        if tag is None and "+" in prompt:
            # A swarm body keeps its plain ``+<project>`` tags until it starts.
            tag = leading_vcs_tag(self._expand_tags(prompt))
        if tag is not None:
            return tag.strip()
        return None if is_proc else DEFAULT_VCS_WORKFLOW_PREFIX

    def project(self, ref: str | None) -> ProjectTagTarget | None:
        """Return the project *ref* names, or ``None`` for a Patch."""
        from sase.macro._directive_alt_project import project_for_vcs_tag

        catalog = self._load_catalog() if ref is not None else None
        if catalog is None:
            return None
        if ref and catalog.configured:
            from sase.agent.launch_configured import configured_ref
            from sase.agent.multi_prompt_vcs import extract_vcs_ref

            target = extract_vcs_ref(ref)
            if target and (row := configured_ref(*target, catalog)):
                return next(
                    (t for t in catalog.targets if t.key == row.project_key), None
                )
        return project_for_vcs_tag(ref, catalog)

    def _expand_tags(self, prompt: str) -> str:
        from sase.project_tags import expand_project_tags_with_catalog

        catalog = self._load_catalog()
        if catalog is None:
            return prompt
        return expand_project_tags_with_catalog(prompt, catalog)

    def _load_catalog(self) -> ProjectTagCatalog | None:
        if not self._loaded:
            from sase.project_tags import ensure_project_tag_catalog

            self._catalog = ensure_project_tag_catalog()
            self._loaded = True
        return self._catalog


def _check_size(slots: Sequence[object]) -> None:
    if len(slots) > _MAX_PLANNED_SLOTS:
        raise DirectiveError(
            f"This prompt starts more than {_MAX_PLANNED_SLOTS} agents"
        )


__all__ = [
    "LaunchSlotPlan",
    "plan_launch_slots",
    "plan_segment_slots",
]
