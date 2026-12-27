"""Bead ownership steps of the runner bootstrap phase.

Records the bead a run was launched for, consumes the one-shot force-reuse
marker, and holds the run's bead while it waits on its dependencies.
"""

from __future__ import annotations

import os
from typing import Any

from sase.agent.force_reuse_bead import ForceReuseBeadAssociation
from sase.axe.run_agent_phases import AgentInfo
from sase.axe.run_agent_runner_state import RunnerRunState
from sase.bead.claims import (
    BeadClaimMarker,
    claim_bead_for_waiting_agent,
    retain_in_progress_bead_for_replacement,
    retain_in_progress_bead_for_session,
    write_bead_claim_marker,
)


def record_assigned_launch_bead(
    state: RunnerRunState, info: AgentInfo, agent_meta: dict[str, Any]
) -> None:
    """Record the launch bead of a prompt that names one with ``%id(bead=…)``.

    ``sase bead work`` passes the launch bead itself. Anything else that binds
    its agent to a bead was launched for that bead just the same.
    """
    from sase.agent.launch_bead import (
        LAUNCH_BEAD_ID_FIELD,
        assigned_launch_bead_fields,
    )
    from sase.core.agent_meta_update import update_agent_meta_locked

    if info.bead_id is None or agent_meta.get(LAUNCH_BEAD_ID_FIELD):
        return
    fields = assigned_launch_bead_fields(
        info.bead_id,
        state.project_name,
        deliberate=agent_meta.get("prompt_origin") == "typed",
    )
    agent_meta.update(fields)
    update_agent_meta_locked(state.artifacts_dir, lambda live: live.update(fields))


def force_reuse_bead_association_for_run(
    *,
    agent_name: str | None,
    bead_id: str | None,
) -> ForceReuseBeadAssociation | None:
    """Consume the one-shot replacement marker if it matches this run."""
    from sase.agent.force_reuse_bead import consume_force_reuse_bead_association
    from sase.bead.force_reuse import same_current_owner_agent_name

    association = consume_force_reuse_bead_association(os.environ)
    if association is None or agent_name is None or bead_id is None:
        return None
    if association.bead_id != bead_id:
        return None
    if not same_current_owner_agent_name(association.owner_name, agent_name):
        return None
    return association


def claim_bead_before_wait(
    state: RunnerRunState,
    info: AgentInfo,
    *,
    force_reuse_bead_association: ForceReuseBeadAssociation | None,
) -> None:
    """Hold this run's bead across the wait so a peer cannot take it."""
    if info.bead_id is None or state.agent_name is None or not state.project_name:
        return
    if (
        force_reuse_bead_association is not None
        and retain_in_progress_bead_for_replacement(
            project_name=state.project_name,
            bead_id=info.bead_id,
            agent_name=state.agent_name,
            prior_owner=force_reuse_bead_association.owner_name,
        )
    ):
        return
    from sase.plan_chain import agent_session_value

    raw_session_owner = agent_session_value(info.meta)
    session_owner = (
        raw_session_owner.strip()
        if isinstance(raw_session_owner, str) and raw_session_owner.strip()
        else None
    )
    if session_owner and retain_in_progress_bead_for_session(
        project_name=state.project_name,
        bead_id=info.bead_id,
        agent_name=state.agent_name,
        session_owner=session_owner,
    ):
        return
    claim_agent_name = session_owner or state.agent_name
    if not claim_bead_for_waiting_agent(
        project_name=state.project_name,
        bead_id=info.bead_id,
        agent_name=claim_agent_name,
    ):
        return
    state.held_bead_claim = BeadClaimMarker(
        bead_id=info.bead_id,
        agent_name=claim_agent_name,
        project_name=state.project_name,
    )
    write_bead_claim_marker(
        state.artifacts_dir,
        project_name=state.project_name,
        bead_id=info.bead_id,
        agent_name=claim_agent_name,
    )
