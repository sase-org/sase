"""Predecessor inheritance steps of the runner bootstrap phase.

Captures or inherits the commit-finalizer baseline and, on strict recovery
boots, proves that every required inheritance effect finished before the
provider may run.
"""

from __future__ import annotations

import json
import os
from typing import Any

from sase.axe.run_agent_phases import AgentInfo
from sase.axe.run_agent_runner_state import RunnerRunState
from sase.core.process_identity import process_identity_token


def capture_commit_finalizer_baseline(
    artifacts_dir: str,
    *,
    workspace_dir: str | None = None,
    workspace_num: int | None = None,
    project_name: str | None = None,
    strict_recovery: bool = False,
) -> bool:
    """Snapshot pre-existing repository checkouts before this agent's first turn.

    An agent-session-attach continuation inherits its parent's baseline instead of
    capturing a fresh one: it runs in the same lane/workspace as its parent,
    so the parent's still-uncommitted work is this run's own responsibility
    to commit, not foreign dirt to exclude (plan
    ``202608/lane_baseline_inheritance.md``).

    Returns ``True`` when the parent's baseline was inherited.

    Deferred imports avoid a module-load cycle between ``sase.axe`` and
    ``sase.llm_provider``, the same constraint ``_invoke.py`` works around
    with its own lazy ``run_agent_helpers`` imports.
    """
    from sase.agent.hijack.recovery_successor import (
        RECOVERY_STRICT_ENV,
        RecoveryInheritanceError,
    )
    from sase.llm_provider.commit_finalizer_baseline import capture_dirty_baseline
    from sase.llm_provider.commit_finalizer_config import (
        resolve_finalizer_project_dir,
    )

    from sase.agent.agent_session_attach import (
        AgentSessionAttachError,
        load_agent_session_attach_plan_from_env,
    )

    strict = strict_recovery or os.environ.get(RECOVERY_STRICT_ENV) == "1"
    try:
        plan = load_agent_session_attach_plan_from_env()
    except AgentSessionAttachError as exc:
        if strict:
            raise RecoveryInheritanceError(
                "recovery requires the predecessor attach plan for baseline "
                f"inheritance: {exc}"
            ) from exc
        plan = None
    if plan is None and strict:
        raise RecoveryInheritanceError(
            "recovery requires the predecessor attach plan for baseline "
            "inheritance: no attach plan in the child environment"
        )
    if plan is not None:
        from sase.llm_provider.commit_finalizer_inheritance import (
            commit_inheritance_source,
            inherit_commit_finalizer_responsibility,
        )

        predecessor_dir, predecessor_name = commit_inheritance_source(plan)
        source_diagnostic = None
        if (plan.predecessor_name or plan.predecessor_artifacts_dir) and (
            predecessor_dir != plan.predecessor_artifacts_dir
        ):
            source_diagnostic = (
                f"Predecessor {plan.predecessor_name or 'unknown'} artifacts "
                f"({plan.predecessor_artifacts_dir or 'missing parent_timestamp'}) "
                f"are unavailable; inheriting from attach parent {plan.parent_name}."
            )
        if inherit_commit_finalizer_responsibility(
            parent_artifacts_dir=predecessor_dir,
            child_artifacts_dir=artifacts_dir,
            predecessor_name=predecessor_name,
            successor_name=plan.agent_name,
            project_name=project_name or plan.parent_project_name,
            parent_workspace_dir=plan.parent_workspace_dir,
            child_workspace_dir=workspace_dir,
            workspace_num=(
                workspace_num
                if workspace_num is not None
                else plan.parent_workspace_num
            ),
            source_diagnostic=source_diagnostic,
        ):
            if strict:
                _require_clean_recovery_inheritance(artifacts_dir)
            return True
        if strict:
            raise RecoveryInheritanceError(
                "recovery requires the predecessor's commit-finalizer "
                "baseline: inheritance reported failure and a fresh dirty "
                "baseline must not replace it"
            )
    capture_dirty_baseline(resolve_finalizer_project_dir(), artifacts_dir)
    return False


def _require_clean_recovery_inheritance(artifacts_dir: str) -> None:
    """Fail a recovery boot when inheritance left partial-repo diagnostics.

    :func:`inherit_commit_finalizer_responsibility` logs partial
    opened-repository failures as diagnostics while still reporting success;
    for recovery those paths must report failure instead, before any provider
    executes.
    """
    from sase.agent.hijack.recovery_successor import RecoveryInheritanceError
    from sase.llm_provider.commit_finalizer_inheritance import (
        INHERITANCE_DIAGNOSTICS_FILENAME,
    )

    diagnostics_path = os.path.join(artifacts_dir, INHERITANCE_DIAGNOSTICS_FILENAME)
    try:
        with open(diagnostics_path, encoding="utf-8") as f:
            payload = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return
    diagnostics = payload.get("diagnostics") if isinstance(payload, dict) else None
    if diagnostics:
        detail = "; ".join(str(item) for item in diagnostics)
        raise RecoveryInheritanceError(
            "recovery requires all opened-repository obligations: " + detail
        )


def enforce_strict_recovery_bootstrap(
    state: RunnerRunState, info: AgentInfo
) -> dict[str, Any] | None:
    """Prove required inheritance before provider execution on recovery boots.

    On strict recovery boots (``SASE_HIJACK_RECOVERY_STRICT=1``) this
    collects the child-side observation -- bound goal, bead claim, live
    permission record, baseline fingerprints, opened-repository inventory,
    and effective model -- and validates it against the reservation
    descriptor the executor bound before dispatch. The versioned ack is
    persisted only after every required bootstrap effect finished. Any
    failure raises a coded :class:`RecoveryInheritanceError` subclass so the
    runner records a typed stop and never invokes the provider. Non-recovery boots return
    ``None`` without touching the provider path.
    """
    from sase.agent.hijack.recovery_successor import RECOVERY_STRICT_ENV

    if os.environ.get(RECOVERY_STRICT_ENV) != "1":
        return None
    from sase.agent import agent_session_attach
    from sase.agent.hijack.recovery_successor import (
        RECOVERY_DESCRIPTOR_ENV,
        collect_bootstrap_observation,
        decode_recovery_descriptor,
        enforce_recovery_bootstrap,
    )

    descriptor = decode_recovery_descriptor(os.environ.get(RECOVERY_DESCRIPTOR_ENV))
    try:
        attach_plan = agent_session_attach.load_agent_session_attach_plan_from_env()
    except Exception:
        attach_plan = None
    from sase.llm_provider.commit_finalizer_inheritance import commit_inheritance_source

    parent_artifacts_dir = (
        commit_inheritance_source(attach_plan)[0] if attach_plan is not None else None
    )
    meta = info.meta if isinstance(info.meta, dict) else {}
    raw_effort = meta.get("reasoning_effort")
    if isinstance(raw_effort, str) and raw_effort.strip():
        from sase.llm_provider.registry import honoured_reasoning_effort

        raw_effort = honoured_reasoning_effort(
            info.llm_provider,
            raw_effort,
            model=info.model,
        )
    else:
        raw_effort = None
    observation = collect_bootstrap_observation(
        child_artifacts_dir=state.artifacts_dir,
        parent_artifacts_dir=parent_artifacts_dir,
        successor_name=state.agent_name,
        process_token=process_identity_token(os.getpid()),
        project=state.project_name,
        workspace_num=state.workspace_num,
        workspace_dir=state.workspace_dir,
        provider=info.llm_provider,
        model=info.model,
        effort=raw_effort,
    )
    return enforce_recovery_bootstrap(
        child_artifacts_dir=state.artifacts_dir,
        descriptor=descriptor,
        observation=observation,
    )
