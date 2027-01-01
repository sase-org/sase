"""Tie a typed ``#coder:<plan>`` to the project, session and bead of its plan.

``#coder`` only expands to a sentence about the plan file, so on its own a typed
launch would leave the plan's bead open and miss the check that keeps two agents
off one bead. This runs before macros expand, while the plan is still named. It
rewrites the prompt to what its author could have typed: the project tag, and an
``%id`` that joins the planner's session or names the bead. ``sase plan approve``
settles all of this itself, so its launches pass through unchanged.
"""

from __future__ import annotations

import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sase.agent.launch_project_scope import current_submission
from sase.agent.start_refusal import StartRefusedError

if TYPE_CHECKING:
    from sase.bead.model import Issue
    from sase.macro._parsing_references import MacroReference
    from sase.macro.models import Macro
    from sase.plan_placement import CoderPlacement
    from sase.plan_target import PlanTarget

_CODER_MACRO = "coder"


class _PlanBindRefusedError(StartRefusedError):
    """A typed ``#coder`` must not start for the plan that it names."""

    loop_outcome = "failed"


@dataclass(frozen=True, slots=True)
class _BoundCoders:
    """The segments of a prompt after its coders were tied to their plans."""

    segments: list[str]
    bound: frozenset[int] = frozenset()
    joined: frozenset[int] = frozenset()
    """Those that join a session, whose workspace may be gone or in use."""

    def segment_envs(
        self, envs: list[dict[str, str] | None] | None
    ) -> list[dict[str, str] | None] | None:
        """Return *envs*, letting a joined coder start in another workspace."""
        if not self.joined:
            return envs
        from sase.agent.launch_executor_workspace import (
            PINNED_WORKSPACE_FALLBACK_POOL,
            SASE_AGENT_PINNED_WORKSPACE_FALLBACK,
        )

        fallback = {
            SASE_AGENT_PINNED_WORKSPACE_FALLBACK: PINNED_WORKSPACE_FALLBACK_POOL
        }
        return [
            {**fallback, **(env or {})} if index in self.joined else env
            for index, env in enumerate(envs or [None] * len(self.segments))
        ]


@dataclass(frozen=True, slots=True)
class _Coder:
    """One segment that starts exactly one agent for exactly one plan."""

    index: int
    segment: str
    expanded: str
    has_id: bool
    target: PlanTarget
    project: str
    bead_id: str | None
    placement: CoderPlacement | None
    """The planner's session, if the coder can join it."""


def bind_plan_coders(
    segments: Sequence[str],
    local_macros: dict[str, Macro],
    *,
    submitted: str,
    envs: Sequence[Mapping[str, str] | None] = (),
    may_join: bool = True,
) -> _BoundCoders:
    """Return *segments* with each ``#coder`` tied to the plan that it names.

    *submitted* is the whole prompt, for the refusal that shows it corrected.
    *envs* are the environments the launch passes on. Without *may_join* a coder
    only gets the bead: a unit of a typed launch may start hours later, when the
    planner's session looks different.

    Raises a :class:`StartRefusedError`, also when the takeover check refuses,
    before anything starts. A plan that cannot be tied to anything launches as it
    is. While a prompt is only planned, this does not ask who has the bead.
    """
    from sase.macro.read_only import active_read_only_expansion

    unchanged = _BoundCoders(list(segments))
    if (
        _CODER_MACRO in local_macros
        or not any(f"#{_CODER_MACRO}" in segment for segment in segments)
        or any(_is_settled_elsewhere(env) for env in envs if env)
    ):
        return unchanged

    coders: list[_Coder] = []
    for index, segment in enumerate(segments):
        coder = _find_coder(
            index,
            segment,
            local_macros,
            sole=len(segments) == 1,
            may_join=may_join,
            sessions={
                other.placement.agent_session for other in coders if other.placement
            },
        )
        if coder is not None:
            coders.append(coder)
    if not coders:
        return unchanged
    _refuse_wrong_projects(coders, submitted)
    _refuse_shared_beads(coders)
    if active_read_only_expansion() is None:
        _refuse_held_beads(coders)

    bound = list(segments)
    for coder in coders:
        bound[coder.index] = _bind(coder, local_macros)
    return _BoundCoders(
        bound,
        frozenset(coder.index for coder in coders),
        frozenset(coder.index for coder in coders if coder.placement),
    )


def _is_settled_elsewhere(env: Mapping[str, str]) -> bool:
    """Return whether the launcher that set *env* chose the bead itself."""
    from sase.agent.auto_restart.provenance import PROVENANCE_ENV
    from sase.agent.escalation_lineage import ESCALATION_LINEAGE_ENV
    from sase.bead.work_types import SASE_BEAD_ID_ENV

    return any(
        env.get(name)
        for name in (
            "SASE_PLAN",
            "SASE_AGENT_RETRY_OF_TIMESTAMP",
            SASE_BEAD_ID_ENV,
            ESCALATION_LINEAGE_ENV,
            PROVENANCE_ENV,
        )
    )


def _find_coder(
    index: int,
    segment: str,
    local_macros: dict[str, Macro],
    *,
    sole: bool,
    may_join: bool,
    sessions: set[str | None],
) -> _Coder | None:
    """Return what to tie *segment* to, or ``None`` to launch it as it is."""
    plans = _named_plans(segment)
    if not plans:
        return None
    if len(plans) > 1:
        names = ", ".join(plan.stem for plan in plans)
        _notice(f"One agent was asked to implement several plans ({names})")
        return None
    [plan] = plans

    from sase.macro.directive_edit import prompt_id_arguments
    from sase.macro.read_only import read_only_expansion

    try:
        with read_only_expansion():
            expanded = _expand(segment, local_macros)
            identity = prompt_id_arguments(expanded)
            if identity is not None and identity[1].keys() & {"session", "bead"}:
                return None
            single = _starts_one_agent(expanded, local_macros, sole=sole)
    except Exception:  # noqa: BLE001 - the launch itself reports a bad prompt.
        return None
    if not single:
        _notice(f"Several agents were asked to implement the plan {plan.stem}")
        return None

    from sase.plan_target import resolve_plan_target

    target = resolve_plan_target(plan)
    _refuse_plan(target)
    if target.project is None:
        return None
    bead_id = _open_bead(target)
    placement = (
        _joinable_session(target, bead_id, sessions)
        if may_join and identity is None
        else None
    )
    if bead_id is None and placement is None:
        return None
    return _Coder(
        index=index,
        segment=segment,
        expanded=expanded,
        has_id=identity is not None,
        target=target,
        project=target.project,
        bead_id=bead_id,
        placement=placement,
    )


def _named_plans(text: str) -> list[Path]:
    """Return the plan files that ``#coder`` names in *text*, without repeats."""
    from sase.main.plan_pending_diagnosis import locate_plan_candidates

    plans: dict[Path, Path] = {}
    for reference in _coder_references(text):
        positional, named = reference.parse_arguments()
        selector = positional[0] if positional else named.get("plan_file", "")
        candidates = locate_plan_candidates(selector)
        if len(candidates) == 1:
            plans.setdefault(candidates[0].resolve(), candidates[0])
    return list(plans.values())


def _coder_references(text: str) -> list[MacroReference]:
    if f"#{_CODER_MACRO}" not in text:
        return []
    from sase.macro._literal_zones import literal_zone_ranges
    from sase.macro._parsing_references import iter_macro_references

    literal = literal_zone_ranges(text)
    return [
        reference
        for reference in iter_macro_references(text)
        if reference.name == _CODER_MACRO
        and not any(start <= reference.start < end for start, end in literal)
    ]


def _expand(segment: str, local_macros: dict[str, Macro]) -> str:
    from sase.macro.processor import (
        LAUNCH_DEFERRED_MACRO_NAMES,
        process_macro_references,
    )

    return process_macro_references(
        segment,
        extra_macros=local_macros or None,
        defer_macro_names=LAUNCH_DEFERRED_MACRO_NAMES,
        raise_on_error=True,
    )


def _starts_one_agent(
    expanded: str, local_macros: dict[str, Macro], *, sole: bool
) -> bool:
    from sase.agent.launch_slots import plan_segment_slots
    from sase.macro.alt_inspect import alternations
    from sase.macro.directives import has_typed_launch_directive

    if has_typed_launch_directive(expanded):
        return not alternations(expanded)
    slots = plan_segment_slots(expanded, sole=sole, local_macros=local_macros)
    return len(slots) == 1


def _refuse_plan(target: PlanTarget) -> None:
    """Raise when no coder may start for the plan at all."""
    name = target.path.stem
    if target.awaiting_approval is not None:
        raise _PlanBindRefusedError(
            f"Nothing was started: the plan {name} still waits for your approval.\n"
            "Approve it, which also starts its coder: "
            f"sase plan approve {target.awaiting_approval}"
        )
    if target.tier in ("epic", "legend"):
        raise _PlanBindRefusedError(
            f"Nothing was started: one coder cannot implement {name}, because its "
            f"tier is {target.tier}.\n"
            f"To start all of its work: sase bead work {target.path}"
        )
    bead = target.bead
    if bead is not None and bead.state == "closed" and bead.issue is not None:
        raise _PlanBindRefusedError(
            f"Nothing was started: bead {bead.id} of the plan {name} is closed.\n"
            f"{how_it_closed(bead.issue)}\n"
            f"If there is more to do, open it and launch again: "
            f"sase bead open {bead.id}"
        )


def how_it_closed(issue: Issue) -> str:
    """Return one line on why a closed bead is closed."""
    record = issue.return_record
    if record is not None:
        return f"Its agent returned ({record.outcome.value}): {record.summary.strip()}"
    if reason := (issue.close_reason or "").strip():
        return f"Close reason: {reason}"
    if issue.resolution is not None:
        return f"It was closed as {issue.resolution.value}."
    return "It has no close reason."


def _open_bead(target: PlanTarget) -> str | None:
    """Return the bead to name; one that nobody can read now is the runner's call."""
    bead = target.bead
    if bead is None:
        return None
    if bead.state == "missing":
        _notice(
            f"The plan {target.path.stem} names bead {bead.id}, "
            f"which {_tag(target.project)} does not have"
        )
        return None
    return bead.id


def _joinable_session(
    target: PlanTarget, bead_id: str | None, sessions: set[str | None]
) -> CoderPlacement | None:
    from sase.plan_placement import place_coder

    assert target.project is not None
    placement = place_coder(target.planner, target.project, exact_name=True)
    # Two coders of one prompt cannot both have the session's next name.
    if placement.mode != "session" or placement.agent_session in sessions:
        return None
    if not placement.planner_is_running:
        return placement
    if bead_id is not None:
        return None
    raise _PlanBindRefusedError(
        f"Nothing was started: {target.planner}, which wrote the plan "
        f"{target.path.stem}, is still running.\n"
        f"To stop it first: sase agent kill -n {target.planner}\n"
        "To start a coder next to it, give the coder a name: %id:<name>"
    )


def _refuse_wrong_projects(coders: Sequence[_Coder], submitted: str) -> None:
    """Raise when a prompt names another project than its plan does."""
    wrong = {
        coder.target.path.resolve(): (coder, typed)
        for coder in coders
        if (typed := _typed_project(coder.expanded)) not in (None, coder.project)
    }
    if not wrong:
        return
    lines = [
        f"Nothing was started: the plan {coder.target.path.stem} belongs to "
        f"{_tag(coder.project)}, but the prompt names {_tag(typed)}."
        for coder, typed in wrong.values()
    ]
    corrected = _with_projects(
        submitted, {plan: coder.project for plan, (coder, _typed) in wrong.items()}
    )
    if corrected is None:
        lines.append("Name the plan's project instead.")
    else:
        lines += ["This prompt starts it in the right project:", "", corrected]
    raise _PlanBindRefusedError("\n".join(lines))


def _typed_project(expanded: str) -> str | None:
    """Return the project a prompt names; ``None`` for a Patch or no name at all."""
    ref = _workspace_ref(expanded)
    if ref is None:
        return None
    if ref == "home":
        return ref
    from sase.plan_target import enabled_project

    return enabled_project(ref)


def _workspace_ref(text: str) -> str | None:
    from sase.agent.launch_projects import extract_known_project_vcs_launch_ref
    from sase.agent.multi_prompt_vcs import extract_vcs_ref

    found = extract_vcs_ref(text) or extract_known_project_vcs_launch_ref(text)
    return None if found is None else found[1]


def _with_projects(submitted: str, projects: Mapping[Path, str]) -> str | None:
    """Return *submitted* with the project of each plan in *projects* corrected.

    ``None`` when some plan or project is not in the text, because a macro
    brought it in.
    """
    from sase.macro._parsing_vcs_tags import (
        replace_vcs_workflow_tags,
        split_frontmatter_block,
    )
    from sase.macro._prompt_segments import split_prompt_segments
    from sase.project_aliases import humanize_project_refs_in_prompt
    from sase.project_tags import ensure_project_tag_catalog

    catalog = ensure_project_tag_catalog()
    names = {} if catalog is None else {t.key: t.name for t in catalog.targets}
    # Launch code has spelled the tags out by now; show them as they were typed.
    frontmatter, body = split_frontmatter_block(
        humanize_project_refs_in_prompt(submitted, names)
    )
    pieces, separators = split_prompt_segments(body)
    left = set(projects)
    for index, piece in enumerate(pieces):
        for plan in {path.resolve() for path in _named_plans(piece)} & set(projects):
            if _workspace_ref(piece) is None:
                return None
            pieces[index] = replace_vcs_workflow_tags(piece, _tag(projects[plan]))
            left.discard(plan)
    if left:
        return None
    rebuilt = pieces[0] + "".join(
        separator + piece
        for separator, piece in zip(separators, pieces[1:], strict=True)
    )
    return f"{frontmatter}{rebuilt}".strip()


def _refuse_shared_beads(coders: Sequence[_Coder]) -> None:
    seen: set[str] = set()
    for coder in coders:
        if coder.bead_id is None:
            continue
        if coder.bead_id in seen:
            raise _PlanBindRefusedError(
                f"Nothing was started: two agents of this prompt would work on bead "
                f"{coder.bead_id} of the plan {coder.target.path.stem}.\n"
                "Launch one coder for each plan."
            )
        seen.add(coder.bead_id)


def _refuse_held_beads(coders: Sequence[_Coder]) -> None:
    from sase.agent.bead_takeover import refuse_held_bead
    from sase.agent.multi_prompt_references import extract_static_name_directive

    for coder in coders:
        if coder.bead_id is not None:
            refuse_held_bead(
                coder.project,
                coder.bead_id,
                extract_static_name_directive(coder.expanded),
            )


def _bind(coder: _Coder, local_macros: dict[str, Macro]) -> str:
    from sase.macro.directive_edit import prompt_id_arguments, set_prompt_bead
    from sase.project_aliases import canonicalize_project_aliases_in_prompt

    segment = coder.segment
    if coder.placement is not None:
        bead = f", bead={coder.bead_id}" if coder.bead_id else ""
        member = f"{coder.placement.suffix}, session={coder.placement.parent}"
        segment = f"%id({member}{bead})\n{segment}"
    elif coder.bead_id is not None:
        if coder.has_id and prompt_id_arguments(segment) is None:
            # A prompt has one %id, so the bead goes on the one its macro brings.
            segment = _expand(segment, local_macros)
        segment = set_prompt_bead(segment, coder.bead_id)
    if _workspace_ref(coder.expanded) is None:
        # On a line of its own: %if:: must start one too.
        tag = canonicalize_project_aliases_in_prompt(f"{_tag(coder.project)}\n")
        segment = f"{tag}{segment}"
    return segment


def _tag(project: str | None) -> str:
    from sase.project_tags import project_tag_for

    return project_tag_for(project or "home")


def _notice(problem: str) -> None:
    """Say why a coder starts without a bead, once for each submission."""
    from sase.macro.read_only import active_read_only_expansion

    if active_read_only_expansion() is not None:
        return
    text = f"{problem}, so no bead was tied to the launch."
    state = current_submission()
    if state is not None:
        if text in state.notices:
            return
        state.notices.append(text)
    print(f"Note: {text}", file=sys.stderr)


__all__ = ["bind_plan_coders", "how_it_closed"]
