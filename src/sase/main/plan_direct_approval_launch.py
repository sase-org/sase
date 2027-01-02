"""Coder launch ladder for gateless ``sase plan approve`` runs."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from collections.abc import Callable

from sase.main.plan_direct_approval_types import (
    BeadWorkBinding,
    CoderPlacement,
    DirectApprovalPlan,
)


@dataclass
class CoderLaunch:
    """Outcome of the coder launch ladder."""

    coder: object | None = None
    error: str | None = None
    prompt: str = ""
    placement: CoderPlacement | None = None
    notes: tuple[str, ...] = ()


def _host_composed_attach_env(
    prompt: str,
    *,
    project_name: str,
    placement: CoderPlacement,
) -> dict[str, str]:
    """Return a trusted host-composed attach env for a session coder prompt.

    Direct approval and coder recovery launch a host-composed coder when a
    planner/session exists: the prompt's own ``%id(suffix, session=parent)``
    resolves through the existing session placement, but the child must
    inherit the planner's live autonomy record instead of resolving from
    its own prompt. Resolve against the already-selected target project,
    rather than the shell's current project. Human-authored session
    attaches never pass through this helper and keep resolving from their
    own prompt. An expected session attach that cannot be resolved raises
    so the launch ladder records the failure instead of quietly dropping
    inheritance. A coder that cannot join the session still keeps the
    planner's launch bead, role lines and urgency level.
    """
    if placement.mode != "session":
        from sase.agent.launch_bead import (
            LAUNCH_BEAD_ID_FIELD,
            continued_launch_bead_env,
        )
        from sase.axe.agent_meta import read_live_agent_meta
        from sase.axe.queue_weight_stamp import queue_roles_env, urgency_env
        from sase.bead.swarm_owner import swarm_owner_refusal

        planner_dir = placement.planner_artifacts_dir
        if not planner_dir:
            return {}
        planner_meta = read_live_agent_meta(planner_dir)
        launch_bead = planner_meta.get(LAUNCH_BEAD_ID_FIELD)
        planner_owns_bead = not (
            isinstance(launch_bead, str)
            and launch_bead.strip()
            and swarm_owner_refusal(launch_bead, artifacts_dir=planner_dir) is not None
        )
        return {
            **continued_launch_bead_env(
                planner_meta,
                include_swarm_owner=not planner_owns_bead,
            ),
            **queue_roles_env(planner_meta),
            **urgency_env(planner_meta),
        }
    from dataclasses import replace as _replace

    from sase.agent._agent_session_attach_directives import (
        extract_agent_session_attach_directive,
    )
    from sase.agent._agent_session_attach_resolution import (
        resolve_agent_session_attach_plan,
    )
    from sase.agent.detached_child import agent_session_attach_env

    directive = extract_agent_session_attach_directive(prompt)
    if directive is None:
        raise RuntimeError(
            "direct-approval session placement has no agent-session attach directive"
        )
    plan = resolve_agent_session_attach_plan(directive, project_name=project_name)
    return agent_session_attach_env(_replace(plan, host_composed=True))


def launch_coder_once(
    prompt: str,
    local_plan: Path,
    *,
    project_name: str | None = None,
    placement: CoderPlacement | None = None,
    plan_ref: str | None = None,
    bead_work: BeadWorkBinding | None = None,
) -> object:
    """Launch one coder exactly as the historical direct-approval path did.

    With *bead_work* the coder also records the bead it was launched for, so a
    cancel of that bead stops it from here on.
    """
    from sase.agent.launch_cwd import launch_agents_from_cwd
    from sase.agent.launch_executor_workspace import (
        SASE_AGENT_PINNED_WORKSPACE_FALLBACK,
    )

    from sase.axe.commit_expectation_plan import tale_coder_commit_expectation_env
    from sase.axe.queue_weight_stamp import queue_weight_role_env
    from sase.core.runner_slots import WORKER_ROLE

    extra_env: dict[str, str] = {
        "SASE_PLAN": str(
            local_plan
            if bead_work is None or local_plan.is_file()
            else bead_work.content
        ),
        SASE_AGENT_PINNED_WORKSPACE_FALLBACK: "pool",
        # Every ladder rung (session, standalone, transient retry) is a
        # role ``code`` coder, even when it cannot join the planner's session;
        # only the approved tale's ``expect_commit: false`` makes it optional.
        **tale_coder_commit_expectation_env(
            local_plan if bead_work is None else bead_work.content, plan_ref=plan_ref
        ),
        # The plan's opt-out replaces the source above, so the role is separate.
        **queue_weight_role_env(WORKER_ROLE),
    }
    if project_name is not None and placement is not None:
        extra_env.update(
            _host_composed_attach_env(
                prompt,
                project_name=project_name,
                placement=placement,
            )
        )
    if bead_work is not None:
        from sase.agent.launch_bead import launch_bead_env, scrub_launch_bead_env

        # The coder owns this bead now, whatever the planner was launched for.
        scrub_launch_bead_env(extra_env)
        extra_env.update(launch_bead_env(bead_work.bead_id, bead_work.close_event))
    results = launch_agents_from_cwd(
        prompt,
        extra_env=extra_env,
        origin="generated",
    )
    if not results:
        raise RuntimeError("agent launch produced no results")
    return results[0]


def launch_coder_with_fallbacks(
    plan: DirectApprovalPlan,
    local_plan: Path,
    plan_argument: str,
    *,
    launch: Callable[[str, Path], object] | None = None,
    launch_with_placement: Callable[[str, Path, CoderPlacement], object] | None = None,
) -> CoderLaunch:
    """Launch a coder through the planned → standalone → transient ladder."""
    from sase.main.plan_direct_approval import compose_coder_prompt

    notes: list[str] = []
    binding = plan.request.bead_work

    def _launch(prompt: str, launch_plan: Path, placement: CoderPlacement) -> object:
        if binding is not None and binding.before_spawn is not None:
            binding.before_spawn()
        if launch_with_placement is not None:
            return launch_with_placement(prompt, launch_plan, placement)
        if launch is not None:
            return launch(prompt, launch_plan)
        return launch_coder_once(
            prompt,
            launch_plan,
            project_name=plan.project,
            placement=placement,
            plan_ref=plan_argument,
            bead_work=binding,
        )

    # 1. Precheck: the only cheap unlaunchable-machine signal.
    try:
        from sase.config._owner import require_agent_owner_identity

        require_agent_owner_identity()
    except Exception as exc:
        message = str(exc) or type(exc).__name__
        return CoderLaunch(
            coder=None,
            error=message,
            prompt="",
            placement=plan.placement,
            notes=tuple(notes),
        )

    # 2. Planned placement.
    prompt = compose_coder_prompt(
        project_tag=plan.project_tag,
        model_directive=plan.model_directive,
        plan_argument=plan_argument,
        extra_prompt=plan.request.coder_prompt,
        urgency=plan.request.urgency,
        wait=plan.request.wait,
        bead=plan.bead,
        placement=plan.placement,
    )
    try:
        coder = _launch(prompt, local_plan, plan.placement)
        relocation = getattr(coder, "workspace_relocation", None)
        if relocation:
            notes.append(str(relocation))
        return CoderLaunch(
            coder=coder,
            error=None,
            prompt=prompt,
            placement=plan.placement,
            notes=tuple(notes),
        )
    except Exception as exc:
        if _is_fatal(exc):
            return CoderLaunch(
                coder=None,
                error=str(exc) or type(exc).__name__,
                prompt=prompt,
                placement=plan.placement,
                notes=tuple(notes),
            )
        last_error = exc
        last_error_message = str(exc) or type(exc).__name__
        notes.append(f"session attempt failed: {last_error_message}")
        effective_placement = plan.placement
        last_prompt = prompt

    # 3. Standalone fallback when the planned placement needed a session.
    if effective_placement.mode == "session" and not _is_fatal(last_error):
        session_name = (
            effective_placement.agent_session or effective_placement.parent or "unknown"
        )
        standalone = CoderPlacement(
            mode="standalone",
            parent=effective_placement.parent,
            reason=f"agent session launch failed: {last_error_message}",
            planner_artifacts_dir=effective_placement.planner_artifacts_dir,
        )
        try:
            from sase.main.plan_direct_approval_placement import resolve_bead

            bead = resolve_bead(
                plan.source_path if binding is None else binding.content,
                standalone,
                plan.project,
            )
        except Exception:
            bead = None
        if binding is not None and bead != binding.bead_id:
            notes.append(
                f"no standalone coder was tried, because bead {binding.bead_id} "
                "is no longer open for this plan"
            )
            return CoderLaunch(
                coder=None,
                error=last_error_message,
                prompt=last_prompt,
                placement=effective_placement,
                notes=tuple(notes),
            )
        standalone_prompt = compose_coder_prompt(
            project_tag=plan.project_tag,
            model_directive=plan.model_directive,
            plan_argument=plan_argument,
            extra_prompt=plan.request.coder_prompt,
            urgency=plan.request.urgency,
            wait=plan.request.wait,
            bead=bead,
            placement=standalone,
        )
        try:
            coder = _launch(standalone_prompt, local_plan, standalone)
            relocation = getattr(coder, "workspace_relocation", None)
            if relocation:
                notes.append(str(relocation))
            notes.append(
                f"could not join agent session {session_name} "
                f"({last_error_message}); launched standalone"
            )
            return CoderLaunch(
                coder=coder,
                error=None,
                prompt=standalone_prompt,
                placement=standalone,
                notes=tuple(notes),
            )
        except Exception as exc:
            if _is_fatal(exc):
                return CoderLaunch(
                    coder=None,
                    error=str(exc) or type(exc).__name__,
                    prompt=standalone_prompt,
                    placement=standalone,
                    notes=tuple(notes),
                )
            last_error = exc
            last_error_message = str(exc) or type(exc).__name__
            notes.append(f"standalone attempt failed: {last_error_message}")
            effective_placement = standalone
            last_prompt = standalone_prompt

    # 4. One transient retry of the last placement.
    if _is_transient(last_error):
        time.sleep(2)
        try:
            coder = _launch(last_prompt, local_plan, effective_placement)
            relocation = getattr(coder, "workspace_relocation", None)
            if relocation:
                notes.append(str(relocation))
            return CoderLaunch(
                coder=coder,
                error=None,
                prompt=last_prompt,
                placement=effective_placement,
                notes=tuple(notes),
            )
        except Exception as exc:
            last_error = exc
            last_error_message = str(exc) or type(exc).__name__
            notes.append(f"retry attempt failed: {last_error_message}")

    return CoderLaunch(
        coder=None,
        error=last_error_message,
        prompt=last_prompt,
        placement=effective_placement,
        notes=tuple(notes),
    )


def _is_fatal(exc: BaseException) -> bool:
    """Return whether *exc* must stop the ladder immediately."""
    from sase.agent.start_refusal import StartRefusedError

    if isinstance(exc, StartRefusedError):
        return True
    try:
        from sase.agent.launch_guard import DisabledProviderLaunchError

        if isinstance(exc, DisabledProviderLaunchError):
            return True
    except Exception:
        pass
    try:
        from sase.agent.launch_request_types import TypedAdmissionRequiredError

        if isinstance(exc, TypedAdmissionRequiredError):
            return True
    except Exception:
        pass
    try:
        from sase.project_tags.tags import ProjectTagError

        if isinstance(exc, ProjectTagError):
            return True
    except Exception:
        pass
    try:
        from sase.workspace_provider.utils import ProjectProviderMismatchError

        if isinstance(exc, ProjectProviderMismatchError):
            return True
    except Exception:
        pass
    return False


def _is_transient(exc: BaseException) -> bool:
    """Return whether *exc* warrants one retry of the last placement."""
    try:
        from sase.running_field import WorkspaceClaimError

        if isinstance(exc, WorkspaceClaimError):
            return True
    except Exception:
        pass
    if isinstance(exc, (TimeoutError, BlockingIOError, InterruptedError)):
        return True
    try:
        from sase.notification_gates.model_validation import GateError

        if isinstance(exc, GateError) and getattr(exc, "code", None) == "lock_timeout":
            return True
    except Exception:
        pass
    return False


__all__ = ["CoderLaunch", "launch_coder_once", "launch_coder_with_fallbacks"]
