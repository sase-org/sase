"""Turn one task bead into the prompt that ``sase bead work`` launches."""

from __future__ import annotations

from dataclasses import dataclass, replace
import shlex
from typing import TYPE_CHECKING, Any

from sase.bead._cli_work_task_types import TaskBeadWorkError, not_started
from sase.bead._work_sase_block_errors import (
    SaseBlockCompileError,
    SaseBlockRecipeError,
)
from sase.bead.cli_work_context import resolve_task_vcs_launch_context
from sase.bead.launch_refusal import LaunchRefusal
from sase.bead.model import IssueType
from sase.bead.work_queue_flags import urgency_flags
from sase.macro._directive_edit_core import set_prompt_directive
from sase.macro._directive_scan import has_proc_directive
from sase.macro.urgency_directive import format_urgency_directive

if TYPE_CHECKING:
    from sase.agent.launch_timing import LaunchTimingRecorder
    from sase.bead.model import Issue
    from sase.bead.operation_context import BeadOperationContext
    from sase.bead.task_swarm_types import TaskSwarmPlan
    from sase.bead.work_types import ResearchPromptPlan, VCSLaunchContext
    from sase.macro.workflow_models import Workflow


@dataclass(frozen=True)
class _TaskRecipe:
    """What a task launches from, before its prompt is rendered."""

    sase_block_mode: bool
    macro_project: str | None
    project: str
    vcs_context: VCSLaunchContext
    work_task_macro: Workflow | None
    """Set unless the task has a sase block."""
    swarm: TaskSwarmPlan | None
    """Set if SASE plans the agents of the task's block."""


@dataclass(frozen=True)
class TaskPrompt:
    """The rendered launch prompt of one task and how to start it."""

    query: str
    model: str
    vcs_context: VCSLaunchContext
    swarm: TaskSwarmPlan | None
    research_plan: ResearchPromptPlan | None
    """Set if the prompt starts several agents."""
    is_planner: bool | None
    """Set only for a task that is rendered from its sase block."""
    urgency: int | None = None
    """The level that the launch command named."""

    def resume_command(self, task_id: str) -> str:
        """Return the command that launches *task_id* again in the same way."""
        return shlex.join(
            ["sase", "bead", "work", task_id, *urgency_flags(self.urgency)]
        )


def _with_urgency(segment: str, level: int) -> str:
    """Give *segment* the level, in place of one that its recipe names.

    The level goes below the first line, because that one routes the agent to its
    project.
    """
    if has_proc_directive(segment):
        return segment
    first, _newline, rest = set_prompt_directive(segment, {"urgency"}, None).partition(
        "\n"
    )
    return "\n".join([first, format_urgency_directive(level), rest])


def _render_refusal(exc: Exception) -> LaunchRefusal:
    """Classify a failed render, before its cause is lost in a launch error."""
    if isinstance(exc, SaseBlockRecipeError):
        return LaunchRefusal("recipe", exc.safe_reason)
    if isinstance(exc, SaseBlockCompileError):
        return not_started(exc.safe_reason)
    return not_started("could not render the task prompt")


def _is_legacy_research_task(issue: Any) -> bool:
    """Return whether *issue* is a stored research bead without a usable recipe."""
    return (
        issue.issue_type is IssueType.TASK
        and getattr(issue, "task_type", "") == "bob"
        and isinstance(getattr(issue, "task_type_fields", None), dict)
        and issue.task_type_fields.get("mode") == "research"
    )


def resolve_task_recipe(
    issue: Issue,
    *,
    task_id: str,
    bead_context: BeadOperationContext | None,
    timer: LaunchTimingRecorder,
) -> _TaskRecipe:
    """Find the macro, checkout and swarm that *issue* launches with."""
    from sase.bead.macros import (
        BeadMacroNotFoundError,
        resolve_work_task_macro,
    )
    from sase.bead.task_swarm_plan import plan_task_swarm
    from sase.bead.work_sase_block import has_sase_block
    from sase.bead.work_task_swarm import check_swarm_fingerprint

    macro_project = (
        bead_context.project_key
        if bead_context is not None and bead_context.project_key
        else None
    )
    sase_block_mode = has_sase_block(issue)
    if not sase_block_mode and _is_legacy_research_task(issue):
        raise TaskBeadWorkError(
            f"task {task_id} is a legacy bob research task without a sase_block "
            "recipe and cannot launch; add a sase fence with a declared swarm "
            "(for example `#research_swarm`) to the task description and retry. "
            "Legacy `mode=research` without a recipe never launches as a generic "
            "single worker.",
            refusal=LaunchRefusal("recipe", "the task has no sase block"),
        )
    work_task_macro = None
    if not sase_block_mode:
        with timer.stage("macro_lookup"):
            try:
                work_task_macro = resolve_work_task_macro(project=macro_project)
            except (BeadMacroNotFoundError, ValueError) as exc:
                raise TaskBeadWorkError(
                    str(exc),
                    refusal=not_started("no work macro is available on this machine"),
                ) from exc
    with timer.stage("vcs_context"):
        try:
            vcs_context = (
                resolve_task_vcs_launch_context()
                if bead_context is None
                else resolve_task_vcs_launch_context(bead_context=bead_context)
            )
        except ValueError as exc:
            raise TaskBeadWorkError(
                str(exc), refusal=not_started("could not resolve the project checkout")
            ) from exc

    swarm = None
    project = macro_project or vcs_context.project_name
    if sase_block_mode:
        with timer.stage("swarm_plan"):
            swarm = plan_task_swarm(
                issue.task_type_fields["sase_block"],
                bead_id=task_id,
                project=project,
                size=issue.size,
            )
    try:
        check_swarm_fingerprint(issue, swarm)
    except SaseBlockCompileError as exc:
        raise TaskBeadWorkError(str(exc), refusal=_render_refusal(exc)) from exc
    return _TaskRecipe(
        sase_block_mode=sase_block_mode,
        macro_project=macro_project,
        project=project,
        vcs_context=vcs_context,
        work_task_macro=work_task_macro,
        swarm=swarm,
    )


def render_task_recipe(
    issue: Issue,
    recipe: _TaskRecipe,
    *,
    task_id: str,
    feedback: str | None,
    dry_run: bool,
    timer: LaunchTimingRecorder,
    urgency: int | None = None,
) -> TaskPrompt:
    """Render the prompt that starts the worker or swarm of *recipe*."""
    from sase.bead.work import render_task_prompt, task_model_directive_value
    from sase.bead.work_sase_block import (
        CompiledSaseBlock,
        compile_sase_block_task_prompt,
    )
    from sase.bead.work_task_swarm import compile_task_swarm
    from sase.macro._exceptions import MacroError

    research_plan: ResearchPromptPlan | None = None
    compiled_block: CompiledSaseBlock | None = None
    with timer.stage("prompt_render"):
        try:
            if recipe.swarm is not None:
                research_plan = compile_task_swarm(
                    issue,
                    recipe.swarm,
                    project=recipe.project,
                    vcs_context=recipe.vcs_context,
                    feedback=feedback,
                )
                query = research_plan.query
            elif recipe.sase_block_mode:
                compiled_block = compile_sase_block_task_prompt(
                    issue,
                    vcs_context=recipe.vcs_context,
                    macro_project=recipe.macro_project,
                    feedback=feedback,
                    dry_run=dry_run,
                )
                query = compiled_block.query
                research_plan = compiled_block.swarm_plan
            else:
                assert recipe.work_task_macro is not None
                query = render_task_prompt(
                    task_id,
                    model=issue.model,
                    size=issue.size,
                    work_task_macro=recipe.work_task_macro,
                    vcs_context=recipe.vcs_context,
                    feedback=feedback,
                )
        except (MacroError, ValueError) as exc:
            raise TaskBeadWorkError(str(exc), refusal=_render_refusal(exc)) from exc

    if urgency is not None and research_plan is not None:
        research_plan = replace(
            research_plan,
            segments=tuple(
                _with_urgency(segment, urgency) for segment in research_plan.segments
            ),
        )
        query = research_plan.query
    elif urgency is not None:
        query = _with_urgency(query, urgency)
    return TaskPrompt(
        query=query,
        model=(
            compiled_block.model
            if compiled_block is not None
            else task_model_directive_value(issue.model, size=issue.size)
        ),
        vcs_context=recipe.vcs_context,
        swarm=recipe.swarm,
        research_plan=research_plan,
        is_planner=compiled_block.is_planner if compiled_block is not None else None,
        urgency=urgency,
    )


__all__ = ["TaskPrompt", "render_task_recipe", "resolve_task_recipe"]
