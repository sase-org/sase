"""Plan the agents a task's ``sase`` block starts, without starting any.

The preview and the launch both call :func:`plan_task_swarm`, so they cannot
disagree about who runs, who waits for whom, and who returns the task. The rule
that picks the owner lives in sase-core.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from sase.bead._work_sase_block_authored import (
    canonical_project_identity,
    check_local_macro_trust,
    verify_project_override_agreement,
)
from sase.bead._work_sase_block_errors import (
    SaseBlockCompileError,
    diagnostic_compile_error,
)
from sase.bead._task_swarm_references import bind_step_references, step_saves_diff
from sase.bead.task_swarm_types import (
    PlannedSwarmAgent,
    TaskSwarmPlan,
    TaskSwarmRefusal,
    swarm_fingerprint,
)
from sase.bead.work_types import VCSLaunchContext
from sase.core.agent_launch_wire import LaunchFanoutSlotWire
from sase.core.rust import require_rust_binding
from sase.macro._exceptions import MacroError
from sase.macro.directives import PromptDirectives, has_model_directive
from sase.macro.sase_block import SaseBlockAnalysis, analyze_sase_block

_LAND = "land"
_NAME_RE = re.compile(r"[A-Za-z0-9_][\w-]*(\.[A-Za-z0-9_][\w-]*)*", re.ASCII)

#: What to write instead, by refusal code. No message may quote the block.
_MESSAGES = {
    "several_projects": (
        "A swarm runs in one project. Write one task per project, and name no "
        "other project or Patch in a step."
    ),
    "project_position": "Name the project once, at the start of the block.",
    "unknown_project": (
        "The block names a project that isn't set up or enabled on this machine. "
        "Remove it to use the task's own project."
    ),
    "repeat": "`%repeat` can't run in a block. Write each step out after `---`.",
    "dispatch": "`%dispatch` can't run in a block. Remove it to run on this machine.",
    "script_guard": (
        "`%if::` can't run in a block. Use `%if(should_run=...)`, or let an agent "
        "run the check."
    ),
    "proc": "`%proc` can't run in a block. Ask an agent to run the command.",
    "own_identity": (
        "SASE names a swarm's clan and sessions, so neither the block nor a macro "
        "it calls can set `%clan`, `clan=` or `session=`. Name a step with "
        "`%id:<name>`."
    ),
    "mixed_swarm": (
        "A swarm macro that owns its task can't run with other agents. Give it a "
        "task of its own."
    ),
    "standalone_workflow": (
        "A standalone `#!workflow` can't run in a block. Call a macro with "
        "`#<name>`, or start the workflow with `sase run`."
    ),
    "no_agents": "No agent is left to run. Change a `%if(should_run=...)`.",
    "worker": (
        "Remove `#bd/work_task` or `#bob` from the swarm. Each agent gets the "
        "task brief and the owner returns the task."
    ),
    "nothing_before": (
        "The first step has no step before it. Name an agent, as in "
        "`%wait:<name>` or `#fork:<name>`, or remove the reference."
    ),
    "step_name": (
        "A step's name can use letters, digits, `_`, `-` and `.`. Write "
        "`%id:<name>`, such as `%id:impl`."
    ),
    "numbered_name": (
        "A step can't have a number as its name, because child epics use those "
        "names. Use a word, such as `%id:impl`."
    ),
    "branch_name": (
        "One `%id` names every variant of a fork. Write it before the `%{ | }`, "
        "or label the branches, as in `%{fast=... | slow=...}`."
    ),
    "land_name": (
        "SASE adds an agent named `land` here, because several agents finish "
        "last. Rename your step, or add a last step with `%wait`."
    ),
    "duplicate_name": "Two agents have the same name. Give each step its own `%id`.",
    "later_step_wait": (
        "A step waits for a later step. Move it after the step it waits for."
    ),
    "wait_cycle": "Some agents wait for each other. Remove one of the waits.",
    "untrusted_macro": (
        "The block calls a local macro that this machine doesn't trust. Run "
        "`sase config trust allow` in that project after a review."
    ),
}

#: Refusal codes by analyzer error, the most useful one first.
_ANALYZER_CODES = {
    "multiple_projects_in_sase_block": "several_projects",
    "multiple_leading_overrides": "project_position",
    "misplaced_project_override": "project_position",
    "unresolved_project_override": "unknown_project",
    "ambiguous_project_override": "unknown_project",
    "disabled_project_override": "unknown_project",
    "unsupported_repeat_directive": "repeat",
    "unsupported_dispatch_directive": "dispatch",
    "unsupported_if_directive": "script_guard",
    "unsupported_proc_directive": "proc",
    "user_identity_directive": "own_identity",
}


class _Refused(Exception):
    """Stops planning with the reason to report."""

    def __init__(self, code: str, detail: str = "", *, message: str = "") -> None:
        super().__init__(code)
        self.refusal = TaskSwarmRefusal(code, message or _MESSAGES[code], detail)


@dataclass
class _Step:
    """One prompt between separators, and an agent for each variant of it."""

    number: int
    authored_name: str | None
    slots: list[LaunchFanoutSlotWire]
    texts: list[str]
    """Each variant with its macros expanded, which shows every directive."""
    names: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return self.authored_name or f"s{self.number}"


def plan_task_swarm(block: str, *, bead_id: str, project: str) -> TaskSwarmPlan | None:
    """Return the swarm that *block* starts for the task *bead_id*.

    Returns ``None`` when the block takes the ordinary launch path: it starts one
    agent, or it is a single call to a swarm that declares its own owner. A block
    that cannot run gets a plan with only a ``refusal``.

    Runs no command, reserves no name and starts nothing.
    """
    from sase.macro.read_only import read_only_expansion

    try:
        with read_only_expansion():
            return _plan(block, bead_id=bead_id, project=project)
    except _Refused as exc:
        return TaskSwarmPlan(bead_id=bead_id, refusal=exc.refusal)


def render_task_swarm(
    block: str, plan: TaskSwarmPlan, *, project: str
) -> TaskSwarmPlan:
    """Run eligible substitutions once and require the very same launch graph."""
    from sase.macro.read_only import read_only_expansion

    if "$(" not in block:
        return plan
    authored = analyze_sase_block(block, project=project, allow_swarms=True)
    rendered = _render(block, authored, bead_id=plan.bead_id)
    try:
        with read_only_expansion():
            actual = _plan(
                block, bead_id=plan.bead_id, project=project, rendered=rendered
            )
    except _Refused:
        actual = None
    if actual is None or actual.fingerprint != plan.fingerprint:
        reason = "a command in the block changed the swarm"
        raise SaseBlockCompileError(reason, safe_reason=reason)
    return actual


def _plan(
    block: str, *, bead_id: str, project: str, rendered: str | None = None
) -> TaskSwarmPlan | None:
    authored = analyze_sase_block(block, project=project, allow_swarms=True)
    _refuse_unsupported(block, authored)
    if authored.dispatch_macros:
        return None
    from sase.project_tags import ProjectTagError

    several = _starts_several(authored)
    try:
        if authored.errors:
            raise _analyzer_error(authored)
        _check_project(authored, bead_id=bead_id, project=project)
        try:
            check_local_macro_trust(authored, project=project)
        except SaseBlockCompileError as exc:
            raise _Refused("untrusted_macro", str(exc)) from exc
        if rendered is None:
            rendered = _render(block, authored, bead_id=bead_id)
        analysis = analyze_sase_block(rendered, project=project, allow_swarms=True)
        _refuse_unsupported(rendered, analysis)
        several = several or _starts_several(analysis)
        if not rendered.strip():
            return None  # An empty block starts the project's ordinary worker.
        if analysis.errors:
            raise _analyzer_error(analysis)
        if several:
            from sase.bead._work_sase_block_rendered import verify_rendered_block

            verify_rendered_block(
                authored,
                analysis,
                authored_block=block,
                rendered_block=rendered,
                task_id=bead_id,
                allow_swarms=True,
            )
        project_key = canonical_project_identity(project)
        skipped = _skipped_names(rendered, bead_id=bead_id)
        steps = _steps(rendered, bead_id=bead_id, project=project)
        if sum(len(step.slots) for step in steps) == 1:
            return None
        _check_expanded_steps(steps, project_key)
        _name_agents(steps)
        agents = _agents(steps, bead_id=bead_id, skipped=skipped)
    except _Refused as exc:
        if several or exc.refusal.code == "no_agents":
            raise
        # The ordinary path explains what is wrong with a one-agent block.
        return None
    except (MacroError, ProjectTagError, ValueError) as exc:
        if not several:
            return None
        raise _unplannable(exc, bead_id=bead_id) from exc
    return _owned(
        agents,
        steps,
        bead_id=bead_id,
        project_key=project_key,
        output_stores=authored.output_stores,
    )


def _starts_several(analysis: SaseBlockAnalysis) -> bool:
    return analysis.step_count > 1 or analysis.fork_count > 0


# --- Refusals ------------------------------------------------------------------


def _refuse_unsupported(text: str, analysis: SaseBlockAnalysis) -> None:
    """Refuse the shapes no block can run, even one that starts one agent."""
    from sase.macro._literal_zones import literal_zone_ranges
    from sase.macro._parsing import iter_macro_references

    found = {error.code: error.message for error in reversed(analysis.errors)}
    if _starts_several(analysis) and not analysis.dispatch_macros:
        if analysis.worker_macros or any(
            call.name in {"bd/work_task", "bob"} for call in analysis.macros
        ):
            raise _Refused("worker")
        for error in analysis.errors:
            if error.code == "missing_required_arg":
                # Only the catalog's input name can go in a public refusal.
                match = re.match(r"Missing required argument `([\w-]+)`", error.message)
                if match:
                    raise _Refused(
                        "invalid_block",
                        error.message,
                        message=f"Supply the missing macro input `{match[1]}`.",
                    )
    for analyzer_code, code in _ANALYZER_CODES.items():
        if analyzer_code in found:
            raise _Refused(code, found[analyzer_code])
    if analysis.dispatch_macros and "competing_workers" in found:
        raise _Refused("mixed_swarm", found["competing_workers"])
    literal = literal_zone_ranges(text)
    for ref in iter_macro_references(text):
        if ref.is_standalone_marker and not any(
            ref.start < end and ref.end > start for start, end in literal
        ):
            raise _Refused("standalone_workflow", ref.raw)


def _refuse_directives(directives: PromptDirectives) -> None:
    """Refuse a directive that only showed once a macro's template ran."""
    checks = {
        "repeat": directives.repeat_count,
        "dispatch": directives.dispatch,
        "script_guard": directives.if_code,
        "proc": directives.proc_code,
        "own_identity": directives.clan
        or directives.agent_session_attach_parent
        or directives.bead_id,
    }
    for code, value in checks.items():
        if value is not None:
            raise _Refused(code)


def _analyzer_error(analysis: SaseBlockAnalysis) -> SaseBlockCompileError:
    return diagnostic_compile_error(
        "; ".join(f"[{error.code}] {error.message}" for error in analysis.errors),
        [error.code for error in analysis.errors],
    )


def _unplannable(exc: Exception, *, bead_id: str) -> _Refused:
    if (
        isinstance(exc, SaseBlockCompileError)
        and exc.safe_reason != SaseBlockCompileError.safe_reason
    ):
        reason = exc.safe_reason
        return _Refused(
            "invalid_block", str(exc), message=f"{reason[0].upper()}{reason[1:]}."
        )
    return _Refused(
        "invalid_block",
        str(exc),
        message=(
            "This machine can't plan the block. Run "
            f"`sase bead work {bead_id} --dry-run` to see why."
        ),
    )


def _check_project(analysis: SaseBlockAnalysis, *, bead_id: str, project: str) -> None:
    try:
        verify_project_override_agreement(
            analysis,
            issue_id=bead_id,
            vcs_context=VCSLaunchContext(vcs_workflow="", project_name=project),
        )
    except SaseBlockCompileError as exc:
        raise _Refused("several_projects", str(exc)) from exc


def _check_expanded_steps(steps: Iterable[_Step], project_key: str) -> None:
    """A nested macro can introduce another project or a worker."""
    from sase.macro._directive_alt_project import launch_target

    for step in steps:
        for text in step.texts:
            if "#bob" in text or "#bd/work_task" in text:
                syntax = analyze_sase_block(
                    text, include_macros=False, allow_swarms=True
                )
                if any(call.name in {"bd/work_task", "bob"} for call in syntax.macros):
                    raise _Refused("worker")
            ref, target = launch_target(text)
            if ref is not None and (target is None or target.key != project_key):
                raise _Refused("several_projects", ref)


# --- Steps ---------------------------------------------------------------------


def _render(block: str, analysis: SaseBlockAnalysis, *, bead_id: str) -> str:
    from sase.bead.work_sase_block import render_authored_block, strip_spans
    from sase.macro.cmdsub_source import resolve_provenance

    return render_authored_block(
        strip_spans(
            block, [(ref.start, ref.end) for ref in analysis.leading_project_refs]
        ),
        bead_id=bead_id,
        provenance=resolve_provenance(None),
    )


def _skipped_names(rendered: str, *, bead_id: str) -> set[str]:
    """Return the names of steps that ``%if(should_run=false)`` leaves out."""
    from sase.core.agent_launch_facade import filter_conditional_prompt_text
    from sase.macro._fenced_blocks import protect_fenced_blocks, unprotect_fenced_blocks

    fenced: list[str] = []
    pieces = re.split(
        r"^---\s*$", protect_fenced_blocks(rendered, fenced), flags=re.MULTILINE
    )
    names: set[str] = set()
    for piece in pieces:
        text = unprotect_fenced_blocks(piece, fenced)
        if text.strip() and not filter_conditional_prompt_text(text).strip():
            name = _authored_name(text, bead_id=bead_id)
            if name is not None:
                names.add(name)
    return names


def _steps(rendered: str, *, bead_id: str, project: str) -> list[_Step]:
    from sase.agent.launch_slots import plan_segment_slots
    from sase.agent.macro_swarm import expand_macro_swarms_with_metadata
    from sase.agent.multi_prompt import split_segments_protecting_fences
    from sase.core.agent_launch_facade import filter_conditional_prompt_text
    from sase.macro.directives import has_alt_directive
    from sase.macro.loader import get_all_macros
    from sase.macro.processor import (
        LAUNCH_DEFERRED_MACRO_NAMES,
        process_macro_references_with_catalog,
    )

    catalog = get_all_macros(project=project)

    def expand(text: str) -> str:
        return process_macro_references_with_catalog(
            text,
            catalog,
            preserve_segment_separators=True,
            defer_macro_names=LAUNCH_DEFERRED_MACRO_NAMES | {"bob", "bd/work_task"},
            raise_on_error=True,
        )

    steps: list[_Step] = []
    records = expand_macro_swarms_with_metadata(
        split_segments_protecting_fences(rendered), project=project
    )
    for record in records:
        source = filter_conditional_prompt_text(record.prompt)
        if not source.strip():
            continue
        expanded = expand(source)
        # An ordinary macro can itself call a multi-step macro. Never keep
        # just the first segment of that nested expansion.
        pieces = split_segments_protecting_fences(expanded)
        for piece in pieces or [expanded]:
            original = source if len(pieces) <= 1 else piece
            slots = plan_segment_slots(original, sole=False)
            texts = [expand(slot.prompt) for slot in slots]
            if any(has_alt_directive(text) for text in texts):
                # A macro forks inside a fork, which only the expanded text shows.
                slots = plan_segment_slots(piece, sole=False)
                texts = [slot.prompt for slot in slots]
            steps.append(
                _Step(
                    number=len(steps) + 1,
                    authored_name=_step_name(piece, bead_id=bead_id),
                    slots=slots,
                    texts=texts,
                )
            )
    if not steps:
        raise _Refused("no_agents")
    return steps


# --- Names ---------------------------------------------------------------------


def _step_name(expanded: str, *, bead_id: str) -> str | None:
    """Return the one name that a step's ``%id`` gives to all of its variants."""
    from sase.macro.directives import split_prompt_for_alternatives

    variants = split_prompt_for_alternatives(expanded) or [expanded]
    names = {_authored_name(variant, bead_id=bead_id) for variant in variants}
    if len(names) > 1:
        raise _Refused("branch_name")
    name = names.pop()
    if name is None:
        return None
    if _NAME_RE.fullmatch(name) is None or "--" in name:
        raise _Refused("step_name", name)
    if name.split(".")[0].isdigit():
        raise _Refused("numbered_name", name)
    return name


def _authored_name(text: str, *, bead_id: str) -> str | None:
    from sase.agent.multi_prompt_reference_directives import (
        extract_static_name_directive,
    )

    name = extract_static_name_directive(text)
    return name.removeprefix(f"{bead_id}.") if name is not None else None


def _name_agents(steps: Sequence[_Step]) -> None:
    """Name every agent after its step, its model, or both."""
    taken = {step.label for step in steps}
    for step in steps:
        if len(step.slots) == 1:
            step.names = [step.label]
        elif step.authored_name is not None:
            step.names = [
                f"{step.authored_name}.{suffix}" for suffix in _variant_suffixes(step)
            ]
            taken.update(step.names)
    for step in steps:
        if step.names:
            continue
        # `<bead>.1` would be the name of a child epic.
        names = _variant_suffixes(step)
        if any(name in taken or name.split(".")[0].isdigit() for name in names):
            names = [f"{step.label}.{name}" for name in names]
        step.names = names
        taken.update(names)


def _variant_suffixes(step: _Step) -> list[str]:
    """Return each variant's model, or the launch planner's longer suffixes."""
    from sase.macro._directive_alt_naming import fanout_slot_suffixes

    labeled = any(
        not (slot.alt_id or "").replace(".", "").isdigit() for slot in step.slots
    )
    if not labeled:
        models = [_model_label(slot) for slot in step.slots]
        short = [model for model in models if model is not None]
        if len(set(short)) == len(step.slots):
            return short
    return [
        suffix or str(index)
        for index, suffix in enumerate(fanout_slot_suffixes(step.slots), start=1)
    ]


def _model_label(slot: LaunchFanoutSlotWire) -> str | None:
    from sase.llm_provider.registry import model_short_alias_map
    from sase.macro._directive_alt_naming import fanout_slot_model
    from sase.macro._directive_alt_project import safe_fanout_suffix

    model = fanout_slot_model(slot)
    if not model:
        return None
    base = model.rsplit("/", 1)[-1]
    aliases = model_short_alias_map()
    label = aliases.get(model) or aliases.get(base) or base
    return safe_fanout_suffix(label.replace(".", "_"))


# --- Agents --------------------------------------------------------------------


def _agents(
    steps: Sequence[_Step], *, bead_id: str, skipped: set[str]
) -> list[PlannedSwarmAgent]:
    targets: dict[str, tuple[str, ...]] = {}
    for step in steps:
        full_names = tuple(f"{bead_id}.{name}" for name in step.names)
        # A fork's own name means every variant of it.
        targets[step.label] = full_names
    for step in steps:
        for name in step.names:
            targets.setdefault(name, (f"{bead_id}.{name}",))

    agents: list[PlannedSwarmAgent] = []
    previous: tuple[str, ...] = ()
    for step in steps:
        for slot, text, name in zip(step.slots, step.texts, step.names, strict=True):
            directives, wait_names = _directives_and_waits(text, previous)
            _refuse_directives(directives)
            waits: dict[str, None] = {}
            external: dict[str, None] = {}
            for wait_name in wait_names:
                local = wait_name.removeprefix(f"{bead_id}.")
                if local in targets:
                    waits.update(dict.fromkeys(targets[local]))
                elif local not in skipped:
                    external[wait_name] = None
            agents.append(
                PlannedSwarmAgent(
                    name=name,
                    full_name=f"{bead_id}.{name}",
                    step=step.number,
                    model=_shown_model(directives),
                    effort_only=bool(
                        directives.reasoning_effort and not has_model_directive(text)
                    ),
                    waits_for=tuple(waits),
                    external_waits=tuple(external),
                    saves_diff=step_saves_diff(
                        slot.prompt, text, is_fork=len(step.slots) > 1
                    ),
                    prompt=bind_step_references(
                        slot.prompt,
                        text,
                        bead_id=bead_id,
                        previous=previous,
                        targets=targets,
                        skipped=skipped,
                    ),
                )
            )
        previous = targets[step.label]
    return agents


def _directives_and_waits(
    text: str, previous: Sequence[str]
) -> tuple[PromptDirectives, list[str]]:
    """Return *text*'s directives and the agents it waits for, as written.

    A bare ``%wait`` means every agent of the previous step. A bare ``#fork``
    resumes one conversation, so it means only the last of them.
    """
    from sase.agent.multi_prompt_reference_directives import (
        rewrite_bare_wait_directives,
    )
    from sase.agent.multi_prompt_reference_resume import has_bare_resume_reference
    from sase.agent.names import fork_agent_names
    from sase.agent.names._resume import non_explicit_wait_directive_spans
    from sase.macro.directives import extract_prompt_directives

    bound = rewrite_bare_wait_directives(text, previous)
    bare_fork = has_bare_resume_reference(text)
    if non_explicit_wait_directive_spans(bound) or (bare_fork and not previous):
        raise _Refused("nothing_before")
    _, directives = extract_prompt_directives(bound)
    waits = [*directives.wait, *fork_agent_names(text)]
    if bare_fork:
        waits.append(previous[-1])
    return directives, waits


def _shown_model(directives: PromptDirectives) -> str | None:
    model = directives.model
    if directives.model_alias:
        model = f"@{directives.model_alias}"
    if directives.model_alias_overrides:
        pairs = ", ".join(
            f"{alias}={target}"
            for alias, target in sorted(directives.model_alias_overrides.items())
        )
        model = f"{model} ({pairs})" if model else f"({pairs})"
    if directives.reasoning_effort:
        model = f"{model or ''}@{directives.reasoning_effort}"
    return model


# --- Owner ---------------------------------------------------------------------


def _owned(
    agents: list[PlannedSwarmAgent],
    steps: Sequence[_Step],
    *,
    bead_id: str,
    project_key: str,
    output_stores: tuple[str, ...],
) -> TaskSwarmPlan:
    """Return the plan with its owner, adding a land agent when it has none."""
    shape: Mapping[str, object] = require_rust_binding("analyze_swarm_shape")(
        {
            "agents": [
                {
                    "name": agent.full_name,
                    "step": agent.step,
                    "wait_for": list(agent.waits_for),
                }
                for agent in agents
            ]
        }
    )
    problems = shape["problems"]
    assert isinstance(problems, list)
    if problems:
        raise _Refused(str(problems[0]["code"]), str(problems[0]))
    owner = shape["owner"]
    if owner is None:
        if any(_LAND in (step.label, *step.names) for step in steps):
            raise _Refused("land_name")
        loose_ends = shape["loose_ends"]
        assert isinstance(loose_ends, list)
        owner = f"{bead_id}.{_LAND}"
        agents = [
            *agents,
            PlannedSwarmAgent(
                name=_LAND,
                full_name=owner,
                step=steps[-1].number + 1,
                model=None,
                waits_for=tuple(loose_ends),
            ),
        ]
    plan = TaskSwarmPlan(
        bead_id=bead_id,
        agents=tuple(agents),
        owner=str(owner),
        owner_added=shape["owner"] is None,
        output_stores=output_stores,
    )
    return replace(plan, fingerprint=swarm_fingerprint(plan, project_key=project_key))


__all__ = ["plan_task_swarm", "render_task_swarm"]
