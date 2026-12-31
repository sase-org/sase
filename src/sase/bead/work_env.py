"""Launch-environment metadata for ``sase bead work`` automation."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence

from sase.agent.launch_bead import launch_bead_env
from sase.agent.launch_validation import INTERNAL_AGENT_NAME_BYPASS_ENV
from sase.axe.commit_expectation_plan import phase_commit_expectation_env
from sase.axe.commit_expectation_stamp import (
    SOURCE_WORK_TASK_BEAD,
    commit_expectation_launch_env,
)
from sase.bead.model import PhaseSize
from sase.bead.work_plan import EpicWorkPlan
from sase.bead.work_prompt import phase_requires_plan
from sase.bead.work_types import (
    EPIC_CLAN_SUMMARY_SCRIPT,
    EPIC_CLAN_TRIBE,
    SASE_BEAD_ID_ENV,
    SASE_EPIC_BEAD_ID_ENV,
    SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV,
    SASE_EPIC_CLAN_TRIBE_ENV,
    SASE_EPIC_PLAN_REF_ENV,
    SASE_EPIC_PLAN_SNAPSHOT_ENV,
    SASE_PHASE_BEAD_ID_ENV,
)


def epic_work_segment_env(
    plan: EpicWorkPlan,
    *,
    plan_ref: str,
    plan_snapshot: str | None = None,
    launch_names: frozenset[str] | None = None,
    phase_plan_ids: Mapping[str, str] | None = None,
    close_events: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], ...]:
    """Return role metadata for each epic-work launch segment.

    ``SASE_BEAD_ID`` remains the commit-attribution value for the child. The
    narrowly scoped epic fields are consumed while the child's
    ``agent_meta.json`` marker is written, giving ACE a plan/role association
    without overloading ``SASE_PLAN`` or consulting bead storage. Phase
    Direct-implementation phase segments (``xsmall``, ``small``, ``medium``,
    or legacy sizeless phases) carry the expected-commit launch request;
    ``large`` and ``xlarge`` planner segments and the land segment do not. A
    direct phase whose bead carries the approved plan's ``expect_commit: false``
    is stamped ``optional`` with source ``plan:<plan_ref>#<phase>``, where
    *phase_plan_ids* maps its bead ID to the epic-plan phase ID (the bead ID
    labels it otherwise).

    Each segment records its own bead as its launch bead. *close_events* comes
    from :func:`sase.agent.launch_bead.launch_close_events`.
    """
    envs: list[dict[str, str]] = []
    for wave in plan.waves:
        for assignment in wave:
            if launch_names is not None and assignment.agent_name not in launch_names:
                continue
            env = _bead_env(
                assignment.bead_id,
                epic_id=plan.epic_id,
                plan_ref=plan_ref,
                plan_snapshot=plan_snapshot,
                phase_bead_id=assignment.bead_id,
                close_events=close_events,
            )
            if not phase_requires_plan(assignment.size):
                env.update(
                    phase_commit_expectation_env(
                        expect_commit=assignment.expect_commit,
                        plan_ref=plan_ref,
                        phase_id=(phase_plan_ids or {}).get(assignment.bead_id)
                        or assignment.bead_id,
                    )
                )
            if not envs:
                env[SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV] = EPIC_CLAN_SUMMARY_SCRIPT
            envs.append(env)
    if launch_names is None or plan.land_agent_name in launch_names:
        env = _bead_env(
            plan.epic_id,
            epic_id=plan.epic_id,
            plan_ref=plan_ref,
            plan_snapshot=plan_snapshot,
            close_events=close_events,
        )
        if not envs:
            env[SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV] = EPIC_CLAN_SUMMARY_SCRIPT
        envs.append(env)
    return tuple(envs)


def task_work_segment_env(
    bead_id: str,
    *,
    size: PhaseSize | str | None = None,
    is_planner: bool | None = None,
    close_events: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], ...]:
    """Return the task launch environment, stamping direct workers only.

    ``large`` and ``xlarge`` task beads launch ``#plan`` planners and stay
    unstamped until an approved tale launches a coder. Omitted or legacy
    sizeless tasks retain the direct-worker stamp. When *is_planner* is
    explicitly supplied (for compiled ``sase_block`` tasks), it controls
    whether the launch is treated as an unstamped planner or a required
    direct worker.
    """
    planner = phase_requires_plan(size) if is_planner is None else is_planner
    return (
        {
            SASE_BEAD_ID_ENV: bead_id,
            INTERNAL_AGENT_NAME_BYPASS_ENV: "1",
            **launch_bead_env(bead_id, (close_events or {}).get(bead_id)),
            **(
                commit_expectation_launch_env(SOURCE_WORK_TASK_BEAD)
                if not planner
                else {}
            ),
        },
    )


def research_task_work_segment_env(
    bead_id: str,
    segment_names: Sequence[str],
    *,
    lead_name: str,
    declared: bool = True,
    launch_names: Collection[str] | None = None,
    close_events: Mapping[str, str] | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> tuple[dict[str, str], ...]:
    """Return launch environments for a multi-segment swarm task.

    Only the bead-bound member *lead_name* gets ``SASE_BEAD_ID``: the planner
    when the swarm plans, otherwise the ``.final`` lead. Every other segment
    stays unbound from the bead but still records it as its launch bead, so
    canceling the bead reaches the whole swarm, and follows it, so the member
    hears what people change on it. No member stamps a
    project-checkout commit expectation: reports commit to the ``research``
    repository and register as explicit SASE artifacts, and a planner's
    approved plan stamps its own coder. *extra_env* goes to every member.
    """
    envs: list[dict[str, str]] = []
    selected = None if launch_names is None else set(launch_names)
    for name in segment_names:
        if selected is not None and name not in selected:
            continue
        env: dict[str, str] = {
            INTERNAL_AGENT_NAME_BYPASS_ENV: "1",
            **launch_bead_env(
                bead_id,
                (close_events or {}).get(bead_id),
                swarm_owner=None if declared else lead_name,
                follows=() if name == lead_name else (bead_id,),
            ),
            **(extra_env or {}),
        }
        if name == lead_name:
            env[SASE_BEAD_ID_ENV] = bead_id
        envs.append(env)
    return tuple(envs)


def _bead_env(
    bead_id: str,
    *,
    epic_id: str,
    plan_ref: str,
    plan_snapshot: str | None = None,
    phase_bead_id: str | None = None,
    close_events: Mapping[str, str] | None = None,
) -> dict[str, str]:
    env = {
        **launch_bead_env(bead_id, (close_events or {}).get(bead_id)),
        SASE_BEAD_ID_ENV: bead_id,
        SASE_EPIC_BEAD_ID_ENV: epic_id,
        SASE_EPIC_CLAN_TRIBE_ENV: EPIC_CLAN_TRIBE,
        INTERNAL_AGENT_NAME_BYPASS_ENV: "1",
    }
    if plan_ref:
        env[SASE_EPIC_PLAN_REF_ENV] = plan_ref
    if plan_snapshot:
        env[SASE_EPIC_PLAN_SNAPSHOT_ENV] = plan_snapshot
    if phase_bead_id:
        env[SASE_PHASE_BEAD_ID_ENV] = phase_bead_id
    return env


__all__ = [
    "_bead_env",
    "epic_work_segment_env",
    "task_work_segment_env",
]
