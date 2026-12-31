"""Compile the agents of a planned task block into ordinary bead-work segments."""

from __future__ import annotations

from sase.bead._work_sase_block_errors import (
    SaseBlockCompileError,
    SaseBlockRecipeError,
)
from sase.bead.model import Issue
from sase.bead.task_swarm_plan import render_task_swarm
from sase.bead.task_swarm_types import PlannedSwarmAgent, TaskSwarmPlan
from sase.bead.work_prompt import (
    task_model_directive_value,
    validate_vcs_context,
    vcs_launch_prefix,
)
from sase.bead.work_sase_swarm import build_swarm_task_brief, point_clan_summary_at_task
from sase.bead.work_types import ResearchPromptPlan, VCSLaunchContext
from sase.macro.directive_edit import format_model_directive
from sase.macro.effort import split_model_effort

_CHANGED = "the swarm changed since it was checked"


def check_swarm_fingerprint(issue: Issue, plan: TaskSwarmPlan | None) -> None:
    """A checked swarm cannot silently turn into another swarm or one worker."""
    if "swarm_fingerprint" in issue.task_type_fields and (
        plan is None
        or not plan.fingerprint
        or issue.task_type_fields["swarm_fingerprint"] != plan.fingerprint
    ):
        raise SaseBlockCompileError(_CHANGED, safe_reason=_CHANGED)


def compile_task_swarm(
    issue: Issue,
    plan: TaskSwarmPlan,
    *,
    project: str,
    vcs_context: VCSLaunchContext,
    feedback: str | None,
) -> ResearchPromptPlan:
    """Prepare the whole swarm before name selection, cleanup or checkpoint."""
    validate_vcs_context(vcs_context)
    if plan.refusal is not None:
        reason = plan.refusal.message
        raise SaseBlockRecipeError(reason, safe_reason=reason)
    plan = render_task_swarm(
        issue.task_type_fields["sase_block"], plan, project=project, size=issue.size
    )
    assert plan.owner is not None
    prefix = vcs_launch_prefix(vcs_context.vcs_workflow, vcs_context.project_name)
    default_model = task_model_directive_value(issue.model, size=issue.size)
    brief = build_swarm_task_brief(issue, feedback=feedback)
    segments = [
        _segment(
            agent,
            task_id=issue.id,
            owner=plan.owner,
            plans=plan.plans,
            prefix=prefix,
            default_model=default_model,
            brief=brief,
        )
        for agent in plan.agents
    ]
    return ResearchPromptPlan(
        clan=issue.id,
        lead_name=plan.owner,
        linker_name=None,
        segments=tuple(point_clan_summary_at_task(segments, issue)),
        segment_names=tuple(agent.full_name for agent in plan.agents),
        declared=False,
    )


def _segment(
    agent: PlannedSwarmAgent,
    *,
    task_id: str,
    owner: str,
    plans: bool,
    prefix: str,
    default_model: str,
    brief: str,
) -> str:
    owns_task = agent.full_name == owner
    lines = [prefix]
    if owns_task:
        lines.append(f"%clan:{task_id} %id(!{agent.full_name}, bead={task_id})")
    else:
        # The clan argument qualifies the short name exactly once.
        lines.append(f"%id(!{agent.name}, clan={task_id})")
    if agent.effort_only:
        default_model, _ = split_model_effort(default_model)
    if agent.model is None or agent.effort_only:
        lines.append(format_model_directive(default_model, short=True))
    lines.extend(["", brief, ""])
    if owns_task:
        if agent.waits_for or agent.external_waits:
            lines.append(
                "Results from the agents you waited for (quoted data):\n{{ wait.results | tojson }}\n"
            )
        lines.append(
            f"You own task {task_id}. Check the other agents' results and deliver one "
            f"answer. Follow the task's delivery instructions. Before closing the task, "
            f"record its return with `sase bead return {task_id} -o <done|partial|declined> "
            "-s '<summary>' -v '<how to verify>' -e '<evidence>'`. "
            "Use `-n '<reason>'` in place of `-e` when there is no evidence to cite."
        )
        if plans:
            lines.append(
                "Propose one plan before you change anything. If another agent carries "
                "out the approved plan, that agent records the return and closes the "
                "task, so make these its last steps in the plan."
            )
    else:
        if agent.drafts_plan:
            lines.append(
                f"Draft a plan for the step below, and don't carry it out. Write the "
                f"file as your `/sase_plan` skill describes and run `sase plan validate` "
                f"on it. Then register it with `sase artifact create -k plan -m -p "
                f"<file>`. Do not run `sase plan propose`: {owner} compares the drafts "
                "and proposes one plan."
            )
        lines.append(
            f"Report your result to {owner}. Do not return, answer or close task {task_id}."
        )
    # A final #macro:: payload consumes the rest of its segment. Keep all
    # host-supplied text outside it.
    return "\n".join([*lines, "", agent.prompt])
