"""Shared out-of-process agent-session spawn primitive.

Two call sites spawn a detached child agent from inside a live process and
move the caller's workspace claim to it: :mod:`sase.monitor.followup`
(launching the agent named by a monitor's ``monitor_next_action`` once the
monitored command settles) and :mod:`sase.axe.run_agent_retry_spawn`
(handing a failing agent's state to a fresh child on retry). Both used to
hand-roll the timestamp reservation, workflow-name derivation, and
``spawn_agent_subprocess`` call; :func:`spawn_detached_child` is that shared
claim-continuity primitive.

:func:`agent_session_attach_env` and :func:`spawn_agent_session_successor` layer the
``%id(<suffix>, session=<parent>)`` agent-session-attach machinery
(:mod:`sase.agent.agent_session_attach`) on top, for the monitor-follow-up spawn.
They import the low-level ``_agent_session_attach_*`` modules directly rather than
the ``sase.agent.agent_session_attach`` facade, because that facade's
``_agent_session_attach_launch`` submodule imports this module for
``agent_session_attach_env`` -- going through the facade here would cycle back.

Explicitly **not** merged here: ``bead/work.py`` builds ``%id(!name,
bead=...)`` prompt directives and launches through ``launch_agents_from_cwd``,
the user-equivalent launch path with its own validation, gating, and
fan-out. Rerouting it through this primitive would bypass launch validation,
not share it.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import asdict, replace
from typing import TYPE_CHECKING, Any

from sase.agent import _agent_session_attach_resolution as _resolution
from sase.agent import _agent_session_attach_types as _types
from sase.agent.launch_types import AgentLaunchResult
from sase.agent.launch_validation import INTERNAL_AGENT_NAME_BYPASS_ENV
from sase.core.agent_launch_facade import reserve_launch_timestamp_batch

if TYPE_CHECKING:
    from sase.agent.hijack.recovery_successor import RecoveryLineage
    from sase.agent.hijack.spawn_guard import SpawnLatchGuard

AgentSessionAttachDirective = _types.AgentSessionAttachDirective
AgentSessionAttachLaunchPlan = _types.AgentSessionAttachLaunchPlan

#: A ``spawn_agent_subprocess``-shaped callable. Callers that expose their own
#: module-level ``spawn_agent_subprocess`` name for tests to monkeypatch
#: (e.g. :mod:`sase.monitor.followup`) forward it in here instead of this
#: module resolving its own import, so the monkeypatch keeps taking effect.
SpawnFn = Callable[..., AgentLaunchResult]

#: A ``resolve_agent_session_attach_plan``-shaped callable, injectable for tests the
#: same way :func:`sase.agent._agent_session_attach_launch.prepare_agent_session_attach_launch`
#: takes its own resolver.
ResolvePlanFn = Callable[..., AgentSessionAttachLaunchPlan]


def agent_session_attach_env(plan: AgentSessionAttachLaunchPlan) -> dict[str, str]:
    """Encode ``plan`` into the env vars an agent-session-attach child boot reads.

    A child the host composed carries on its predecessor's work, so it also gets
    the predecessor's launch bead. A person's ``%id(…, session=…)`` does not.
    """
    return {
        INTERNAL_AGENT_NAME_BYPASS_ENV: "1",
        _types.AGENT_SESSION_ATTACH_ENV: json.dumps(asdict(plan), sort_keys=True),
        **(
            _continued_launch_bead_env(
                plan.predecessor_artifacts_dir or plan.parent_artifacts_dir
            )
            if plan.host_composed
            else {}
        ),
    }


def _continued_launch_bead_env(
    predecessor_artifacts_dir: str | None,
) -> dict[str, str]:
    if not predecessor_artifacts_dir:
        return {}
    from sase.agent.launch_bead import continued_launch_bead_env
    from sase.axe.agent_meta import read_live_agent_meta

    return continued_launch_bead_env(read_live_agent_meta(predecessor_artifacts_dir))


def _continued_clan_tribe_env(
    predecessor_artifacts_dir: str | None,
) -> dict[str, str]:
    if not predecessor_artifacts_dir:
        return {}
    from sase.agent.clan_membership import continued_clan_tribe_env
    from sase.axe.agent_meta import read_live_agent_meta

    return continued_clan_tribe_env(read_live_agent_meta(predecessor_artifacts_dir))


def spawn_detached_child(
    *,
    project_name: str,
    prompt: str,
    workspace_dir: str,
    workspace_num: int,
    cl_name: str,
    transfer_from_pid: int | None,
    extra_env: dict[str, str] | None = None,
    project_file: str | None = None,
    update_target: str = "",
    history_sort_key: str = "",
    timestamp: str | None = None,
    is_home_mode: bool = False,
    vcs_ref: tuple[str, str] | None = None,
    spawn_fn: SpawnFn | None = None,
    latch_guard: SpawnLatchGuard | None = None,
    predecessor_artifacts_dir: str | None = None,
    predecessor_name: str | None = None,
) -> AgentLaunchResult:
    """Spawn a detached child agent, transferring the caller's workspace claim.

    Reserves a globally unique launch timestamp, derives the
    ``ace(run)-<timestamp>`` workflow name from it, and delegates to
    :func:`sase.agent.launcher.spawn_agent_subprocess` with
    ``retry_transfer_from_pid=transfer_from_pid`` -- the claim-continuity
    call both :mod:`sase.monitor.followup` and
    :mod:`sase.axe.run_agent_retry_spawn` need. ``project_file`` defaults to
    the canonical path for ``project_name`` when the caller does not already
    have one resolved. The child continues ``predecessor_artifacts_dir``'s work,
    so it keeps that turn's launch bead and the tribe its clan was launched in.
    """
    from sase.agent.launcher import spawn_agent_subprocess
    from sase.agent.launch_submission import capture_launch_submitted_at
    from sase.env_contracts import SASE_LAUNCH_SUBMITTED_AT_ENV
    from sase.workflows.utils import get_project_file_path

    extra_env = {
        **_continued_launch_bead_env(predecessor_artifacts_dir),
        **_continued_clan_tribe_env(predecessor_artifacts_dir),
        **(extra_env or {}),
    }
    extra_env.setdefault(
        SASE_LAUNCH_SUBMITTED_AT_ENV,
        capture_launch_submitted_at(),
    )
    spawn = spawn_fn or spawn_agent_subprocess
    timestamp = timestamp or reserve_launch_timestamp_batch(1)[0]
    resolved_project_file = project_file or get_project_file_path(project_name)
    guard = latch_guard
    if guard is None and predecessor_artifacts_dir:
        from sase.agent.hijack.spawn_guard import latch_guard_from_predecessor

        guard = latch_guard_from_predecessor(
            project_file=resolved_project_file,
            session_or_agent=predecessor_name,
            artifacts_dir=predecessor_artifacts_dir,
            member=predecessor_name,
            extra_env=extra_env,
            is_home=is_home_mode,
        )
    spawn_kwargs: dict[str, Any] = {
        "cl_name": cl_name,
        "project_file": resolved_project_file,
        "workspace_dir": workspace_dir,
        "workspace_num": workspace_num,
        "workflow_name": f"ace(run)-{timestamp}",
        "prompt": prompt,
        "timestamp": timestamp,
        "update_target": update_target,
        "project_name": project_name,
        "history_sort_key": history_sort_key,
        "is_home_mode": is_home_mode,
        "vcs_ref": vcs_ref,
        "extra_env": extra_env,
        "retry_transfer_from_pid": transfer_from_pid,
    }
    if guard is not None:
        spawn_kwargs["latch_guard"] = guard
    return spawn(**spawn_kwargs)


def spawn_agent_session_successor(
    directive: AgentSessionAttachDirective,
    *,
    project_name: str,
    project_file: str | None = None,
    prompt: str,
    workspace_dir: str,
    workspace_num: int,
    transfer_from_pid: int | None,
    cl_name: str | None = None,
    agent_session_role: str | None = None,
    update_target: str = "",
    history_sort_key: str = "",
    is_home_mode: bool = False,
    vcs_ref: tuple[str, str] | None = None,
    timestamp: str | None = None,
    extra_env: dict[str, str] | None = None,
    spawn_fn: SpawnFn | None = None,
    resolve_plan: ResolvePlanFn | None = None,
    predecessor_artifacts_dir: str | None = None,
    predecessor_name: str | None = None,
    latch_guard: SpawnLatchGuard | None = None,
) -> AgentLaunchResult:
    """Resolve ``directive`` and spawn the resolved agent-session member.

    Applies the overrides an out-of-process starter must set on its own
    resolved plan (``parent_is_running=False``, the starter's own role, and
    the workspace it is handing off), layers :func:`agent_session_attach_env`, and
    delegates to :func:`spawn_detached_child`. ``vcs_ref`` is the starter's
    VCS workflow type plus ref, forwarded so the child inherits the same
    pre-allocation env the launcher already knows how to emit. The
    subprocess does not report its own name back until it boots, so the
    returned result's ``agent_name`` is always filled in from the resolved
    plan.
    """
    resolve = resolve_plan or _resolution.resolve_agent_session_attach_plan
    plan = resolve(directive, project_name=project_name)
    launch_plan = replace(
        plan,
        parent_is_running=False,
        agent_session_role=agent_session_role or plan.agent_session_role,
        parent_workspace_dir=workspace_dir or plan.parent_workspace_dir,
        parent_workspace_num=workspace_num,
        host_composed=True,
        predecessor_artifacts_dir=(
            predecessor_artifacts_dir or plan.predecessor_artifacts_dir
        ),
        predecessor_name=predecessor_name or plan.predecessor_name,
    )
    if latch_guard is None and launch_plan.predecessor_artifacts_dir:
        from sase.agent.hijack.spawn_guard import latch_guard_from_predecessor

        latch_guard = latch_guard_from_predecessor(
            project_file=project_file,
            session_or_agent=launch_plan.parent_base or launch_plan.parent_arg,
            artifacts_dir=launch_plan.predecessor_artifacts_dir,
            member=launch_plan.predecessor_name,
            extra_env=extra_env,
            is_home=is_home_mode,
        )
    result = spawn_detached_child(
        project_name=project_name,
        project_file=project_file,
        prompt=prompt,
        workspace_dir=workspace_dir,
        workspace_num=workspace_num,
        cl_name=cl_name or launch_plan.agent_name,
        transfer_from_pid=transfer_from_pid,
        update_target=update_target,
        history_sort_key=history_sort_key,
        is_home_mode=is_home_mode,
        extra_env={**agent_session_attach_env(launch_plan), **(extra_env or {})},
        vcs_ref=vcs_ref,
        timestamp=timestamp,
        spawn_fn=spawn_fn,
        latch_guard=latch_guard,
        predecessor_artifacts_dir=(
            predecessor_artifacts_dir or launch_plan.predecessor_artifacts_dir
        ),
        predecessor_name=predecessor_name or launch_plan.predecessor_name,
    )
    return replace(result, agent_name=result.agent_name or launch_plan.agent_name)


def prepare_recovery_successor(
    directive: AgentSessionAttachDirective,
    *,
    project_name: str,
    prompt: str,
    workspace_dir: str,
    workspace_num: int,
    transfer_from_pid: int | None,
    lineage: RecoveryLineage | Mapping[str, Any],
    resolve_plan: ResolvePlanFn | None = None,
    extra_env: dict[str, str] | None = None,
) -> tuple[AgentSessionAttachLaunchPlan, dict[str, str]]:
    """Resolve the exact reserved member for a keep-work recovery successor.

    Narrow seam over the shared agent-session attach resolver (solo-agent
    promotion preserved) with the held workspace pair validated before
    resolution. Returns the resolved plan and the strict-boot child
    environment delta. Raises
    :class:`sase.agent.hijack.recovery_successor.RecoveryInheritanceError`
    before any spawn is attempted.
    """
    from sase.agent.hijack.recovery_successor import (
        prepare_recovery_successor as _prepare,
    )

    return _prepare(
        directive,
        project_name=project_name,
        prompt=prompt,
        workspace_dir=workspace_dir,
        workspace_num=workspace_num,
        transfer_from_pid=transfer_from_pid,
        lineage=lineage,
        resolve_plan=resolve_plan,
        extra_env=extra_env,
    )


def spawn_recovery_successor(
    directive: AgentSessionAttachDirective,
    *,
    project_name: str,
    project_file: str | None = None,
    prompt: str,
    workspace_dir: str,
    workspace_num: int,
    transfer_from_pid: int | None,
    lineage: RecoveryLineage | Mapping[str, Any],
    descriptor: Mapping[str, Any] | None = None,
    cl_name: str | None = None,
    agent_session_role: str | None = None,
    vcs_ref: tuple[str, str] | None = None,
    timestamp: str | None = None,
    extra_env: dict[str, str] | None = None,
    spawn_fn: SpawnFn | None = None,
    resolve_plan: ResolvePlanFn | None = None,
) -> AgentLaunchResult:
    """Spawn a keep-work recovery successor on the exact held workspace pair.

    One resolution (reused for the spawn so the reserved member cannot
    drift), one transfer-or-fresh-claim on the same pair, no pool or ``#0``
    fallback. A reservation descriptor threads into the child environment
    so its boot can prove inheritance before provider execution.
    Delegates to :func:`spawn_agent_session_successor`.
    """
    from sase.agent.hijack.recovery_successor import (
        spawn_recovery_successor as _spawn,
    )

    return _spawn(
        directive,
        project_name=project_name,
        project_file=project_file,
        prompt=prompt,
        workspace_dir=workspace_dir,
        workspace_num=workspace_num,
        transfer_from_pid=transfer_from_pid,
        lineage=lineage,
        descriptor=descriptor,
        cl_name=cl_name,
        agent_session_role=agent_session_role,
        vcs_ref=vcs_ref,
        timestamp=timestamp,
        extra_env=extra_env,
        spawn_fn=spawn_fn,
        resolve_plan=resolve_plan,
    )


__all__: list[str] = [
    "AgentSessionAttachDirective",
    "SpawnFn",
    "agent_session_attach_env",
    "prepare_recovery_successor",
    "spawn_detached_child",
    "spawn_agent_session_successor",
    "spawn_recovery_successor",
]
