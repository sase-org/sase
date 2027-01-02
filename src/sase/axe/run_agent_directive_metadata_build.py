"""Assemble launch metadata for run-agent directives."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sase.axe._run_agent_directive_metadata_shared import (
    invalid_queue_weight_message,
)
from sase.axe.queue_weight_stamp import (
    choose_turn_role,
    epic_weight_role,
    session_weight_role,
    stamp_role_capacity,
    stamp_turn_queue_weight,
)
from sase.axe.run_agent_directive_metadata_inputs import (
    DEFAULT_QUEUE_WEIGHT,
    AgentMetadataInputs,
)
from sase.axe.run_agent_directive_metadata_preserved import session_root_tab
from sase.core.process_identity import process_identity_token
from sase.core.runner_slots import (
    AGENT_ROLE_KEY,
    resolve_turn_queue_weight,
)
from sase.core.runner_slots.queue_roles import (
    QUEUE_ROLES_KEY,
    merge_queue_roles,
    read_queue_roles,
)
from sase.core.runner_slots.urgency import (
    job_urgency_level,
    picked_urgency,
    read_urgency_level,
    turn_urgency,
    turn_urgency_level,
    urgency_config,
)
from sase.core.runner_slots.role_capacity import (
    ROLE_CAPACITY_KEY,
    has_typed_capacity,
)
from sase.core.runner_slots.role_grant import (
    ROLE_GRANT_KEY,
)
from sase.plan_chain import (
    AGENT_SESSION_KEY,
    agent_session_role_value,
    set_agent_session_fields,
)

if TYPE_CHECKING:
    from sase.agent.agent_session_attach import AgentSessionAttachLaunchPlan
    from sase.agent.clan_membership import ClanMembershipPlan
    from sase.macro.directives import PromptDirectives


def build_agent_meta(
    inputs: AgentMetadataInputs,
    *,
    directives: PromptDirectives,
    agent_name: str | None,
    agent_tribe: str | None,
    agent_session_attach_plan: AgentSessionAttachLaunchPlan | None,
    clan_membership_plan: ClanMembershipPlan | None,
) -> dict[str, Any]:
    """Build launch metadata after the agent identity has been allocated."""
    pid = os.getpid()
    agent_meta: dict[str, Any] = {
        "pid": pid,
        "process_identity": process_identity_token(pid),
        "workspace_dir": inputs.workspace_dir,
        "workspace_num": inputs.workspace_num,
    }
    if inputs.output_path:
        agent_meta["output_path"] = inputs.output_path
    if agent_name:
        agent_meta["name"] = agent_name
    if inputs.bead_id:
        agent_meta["bead_id"] = inputs.bead_id
    if inputs.wait_names:
        agent_meta["wait_for"] = inputs.wait_names
    if inputs.wait_identity_deps:
        agent_meta["wait_for_artifacts"] = inputs.wait_identity_deps
    if inputs.wait_fork_sources:
        agent_meta["wait_for_fork_sources"] = inputs.wait_fork_sources
    if inputs.wait_beads:
        agent_meta["wait_for_beads"] = inputs.wait_beads
    if inputs.wait_hoods:
        agent_meta["wait_for_hoods"] = inputs.wait_hoods
    if inputs.wait_for_epics_of:
        agent_meta["wait_for_epics_of"] = list(inputs.wait_for_epics_of)
    if directives.wait_duration is not None:
        agent_meta["wait_duration"] = directives.wait_duration
    if directives.wait_until is not None:
        agent_meta["wait_until"] = directives.wait_until
    if directives.queue_capacity is not None:
        agent_meta["queue_capacity"] = directives.queue_capacity
        agent_meta["queue_capacity_explicit"] = True
        agent_meta.pop("queue_capacity_multiplier", None)
    elif directives.queue_capacity_multiplier is not None:
        agent_meta["queue_capacity_multiplier"] = directives.queue_capacity_multiplier
        agent_meta.pop("queue_capacity", None)
        agent_meta.pop("queue_capacity_explicit", None)
    if directives.wait_priority is not None:
        agent_meta["wait_priority"] = directives.wait_priority
    authored_queue_weight = (
        directives.queue_weight
        if directives.queue_weight_explicit and directives.queue_weight is not None
        else DEFAULT_QUEUE_WEIGHT
    )
    authored_queue_weight_explicit = directives.queue_weight_explicit
    agent_meta["queue_weight"] = authored_queue_weight
    agent_meta["queue_weight_explicit"] = directives.queue_weight_explicit
    if inputs.model:
        agent_meta["model"] = inputs.model
    if inputs.llm_provider:
        agent_meta["llm_provider"] = inputs.llm_provider
    if inputs.reasoning_effort:
        agent_meta["reasoning_effort"] = inputs.reasoning_effort
    if inputs.model_alias:
        agent_meta["model_alias"] = inputs.model_alias
    if inputs.model_alias_trail:
        agent_meta["model_alias_trail"] = inputs.model_alias_trail
    if inputs.model_alias_origin:
        agent_meta["model_alias_origin"] = inputs.model_alias_origin
    if inputs.model_alias_reservation:
        agent_meta["model_alias_reservation"] = inputs.model_alias_reservation
    if inputs.model_alias_overrides:
        agent_meta["model_alias_overrides"] = inputs.model_alias_overrides
    if inputs.vcs_provider:
        agent_meta["vcs_provider"] = inputs.vcs_provider
    from sase.autonomy.record import (
        apply_record_meta_patch,
        autonomy_inherit_record,
        read_record,
        resolve_selection,
    )

    if directives.auto_enabled and directives.auto_argument is not None:
        auto_selection: str | None = directives.auto_argument
    elif directives.auto_enabled:
        auto_selection = ""
    elif bool(getattr(directives, "auto_present", False)):
        auto_selection = "manual"
    else:
        auto_selection = None
    host_composed = bool(
        agent_session_attach_plan
        and getattr(agent_session_attach_plan, "host_composed", False)
    )
    inherited_record: dict[str, Any] | None = None
    if host_composed and agent_session_attach_plan is not None:
        # Host-composed attach children inherit the parent member's live
        # record; the prompt's own %auto, if any, narrows under agent
        # semantics. A human %id(..., session=...) launch keeps resolving
        # from its own prompt (host_composed False).
        parent_meta = _read_parent_agent_meta(agent_session_attach_plan)
        predecessor = read_record(parent_meta) if parent_meta else None
        if predecessor is not None:
            try:
                outcome = autonomy_inherit_record(
                    predecessor,
                    predecessor_name=str(
                        parent_meta.get("name", "")
                        if isinstance(parent_meta, dict)
                        else ""
                    ),
                    explicit_selection=auto_selection,
                    actor_kind="host",
                )
            except Exception:
                outcome = None
            if isinstance(outcome, dict) and isinstance(outcome.get("record"), dict):
                inherited_record = dict(outcome["record"])
                if outcome.get("status") == "refused":
                    import logging as _logging

                    _logging.getLogger(__name__).info(
                        "autonomy widening refused for host-composed child of %s: %s",
                        (
                            parent_meta.get("name", "")
                            if isinstance(parent_meta, dict)
                            else ""
                        ),
                        outcome.get("reason", ""),
                    )
        else:
            # An unreadable predecessor must not let a host-composed child
            # adopt a wider authored policy: fail closed to manual.
            try:
                inherited_record = resolve_selection(
                    None, source="inherited", surface="launch"
                )
            except Exception:
                inherited_record = None
    if inherited_record is not None:
        apply_record_meta_patch(agent_meta, inherited_record)
    else:
        apply_record_meta_patch(
            agent_meta,
            resolve_selection(auto_selection, source="prompt", surface="launch"),
        )
    if directives.hide or inputs.auto_dismiss:
        agent_meta["hidden"] = True
    if agent_tribe:
        agent_meta["tribe"] = agent_tribe
    if directives.name_template and directives.name:
        agent_meta["agent_name_template"] = directives.name

    from sase.linked_repos import linked_repo_metadata_from_env

    linked_repos = linked_repo_metadata_from_env()
    if linked_repos:
        # Canonical key plus the deprecated alias for existing readers.
        agent_meta["linked_repos"] = linked_repos
        agent_meta["sibling_repos"] = linked_repos

    from sase.axe.chop_agents import agent_meta_from_chop_env

    chop_meta = agent_meta_from_chop_env()
    agent_meta.update(chop_meta)
    agent_meta.update(inputs.preserved)
    if inputs.reasoning_effort:
        agent_meta["reasoning_effort"] = inputs.reasoning_effort
    elif inputs.model or inputs.llm_provider:
        agent_meta.pop("reasoning_effort", None)
    if inputs.model_alias_reservation is not None:
        agent_meta["model_alias_reservation"] = inputs.model_alias_reservation
    if inputs.bare_wait is not None:
        agent_meta["bare_wait"] = dict(inputs.bare_wait)
    _apply_agent_tab_directive(agent_meta, directives)
    if authored_queue_weight_explicit:
        agent_meta["queue_weight"] = authored_queue_weight
        agent_meta["queue_weight_explicit"] = True
    agent_meta.update(inputs.epic_work)
    if inputs.vcs_ref:
        agent_meta["vcs_ref"] = [inputs.vcs_ref[0], inputs.vcs_ref[1]]
    if inputs.cl_name:
        agent_meta["patch_name"] = inputs.cl_name
        agent_meta["changespec_name"] = inputs.cl_name
        agent_meta.setdefault("cl_name", inputs.cl_name)
    if agent_session_attach_plan:
        _add_agent_session_metadata(agent_meta, agent_session_attach_plan)
    _apply_recovery_lineage_metadata(agent_meta)
    if clan_membership_plan:
        _add_clan_metadata(
            agent_meta,
            directives=directives,
            agent_name=agent_name,
            clan_membership_plan=clan_membership_plan,
        )
    _qualify_agent_identity_metadata(agent_meta)
    _apply_launch_bindings(agent_meta, inputs, agent_session_attach_plan)
    _apply_queue_roles(
        agent_meta,
        inputs,
        own=directives.queue_roles,
        agent_session_attach_plan=agent_session_attach_plan,
    )
    # A re-exec already recorded the level that it started with. A new attempt was
    # handed the one of the attempt before it.
    predecessor_urgency = (
        read_urgency_level(inputs.preserved)
        or inputs.urgency
        or (
            None
            if agent_session_attach_plan is None
            else _predecessor_record(agent_session_attach_plan)
        )
    )
    picked = picked_urgency(inputs.preserved)
    if picked is not None:
        agent_meta.update(picked)
    elif (
        chop_meta
        and not read_urgency_level(predecessor_urgency)
        and not inputs.preserved.get(AGENT_ROLE_KEY)
    ):
        # Only agents proposed by a job carry chop_meta (ambient job-script
        # env is scrubbed at spawn, so Bob tasks dispatched by a job do not).
        agent_meta.update(job_urgency_level(directives.urgency_level))
    else:
        agent_meta.update(
            turn_urgency_level(directives.urgency_level, predecessor_urgency)
        )
    # The commit stamp tells a phase that implements from one that plans first.
    _apply_queue_weight(
        agent_meta,
        inputs,
        prompt_weight=(
            authored_queue_weight if authored_queue_weight_explicit else None
        ),
        prompt_role=directives.agent_role,
        agent_session_attach_plan=agent_session_attach_plan,
    )
    return agent_meta


_BEAD_ASSOCIATION_KEYS = ("bead_id", "phase_bead_id", "epic_bead_id")


def _apply_launch_bindings(
    agent_meta: dict[str, Any],
    inputs: AgentMetadataInputs,
    agent_session_attach_plan: AgentSessionAttachLaunchPlan | None,
) -> None:
    """Bind the commit expectation, bead and recovery goal after role selection."""
    from sase.axe.commit_expectation_stamp import apply_launch_commit_expectation

    predecessor_meta: dict[str, Any] | None = None
    if agent_session_attach_plan is not None and getattr(
        agent_session_attach_plan, "host_composed", False
    ):
        # Repository responsibility follows the starter, not the attach
        # parent used for naming, so the stamp does too.
        predecessor_dir = _host_composed_predecessor_dir(agent_session_attach_plan)
        predecessor_meta = _read_agent_meta(predecessor_dir)
        _inherit_predecessor_bindings(
            agent_meta, agent_session_attach_plan, predecessor_meta or {}
        )
    apply_launch_commit_expectation(
        agent_meta,
        request=inputs.commit_expectation_request,
        agent_session_role=agent_session_role_value(agent_meta),
        host_composed_predecessor_meta=predecessor_meta,
    )


def _inherit_predecessor_bindings(
    agent_meta: dict[str, Any],
    agent_session_attach_plan: AgentSessionAttachLaunchPlan,
    predecessor: dict[str, Any],
) -> None:
    """Carry the bead and, for recovery, the exact predecessor's bound goal.

    Launch-time associations already on ``agent_meta`` always win, and a
    human ``%id(..., session=...)`` launch (``host_composed`` false) does
    not inherit. Missing or corrupt predecessor metadata is nothing to
    inherit.
    """
    from sase.agent.hijack.recovery_successor import HIJACK_LINEAGE_META_KEY

    if (
        HIJACK_LINEAGE_META_KEY in agent_meta
        and agent_session_attach_plan.predecessor_artifacts_dir
        and "goal_id" not in agent_meta
        and "goal" not in agent_meta
    ):
        # A different session member can be the naming parent. Only the
        # interrupted member's goal can satisfy the strict bootstrap check.
        for key in ("goal_id", "goal"):
            goal = predecessor.get(key)
            if isinstance(goal, str) and goal.strip():
                agent_meta["goal_id"] = goal.strip()
                break
    if _bead_association(agent_meta):
        return
    inherited = _bead_association(predecessor)
    if not inherited:
        parent_dir = agent_session_attach_plan.parent_artifacts_dir
        if parent_dir != _host_composed_predecessor_dir(agent_session_attach_plan):
            inherited = _bead_association(_read_agent_meta(parent_dir) or {})
    agent_meta.update(inherited)


def _host_composed_predecessor_dir(
    agent_session_attach_plan: AgentSessionAttachLaunchPlan,
) -> str:
    return (
        getattr(agent_session_attach_plan, "predecessor_artifacts_dir", None)
        or agent_session_attach_plan.parent_artifacts_dir
    )


def _bead_association(meta: dict[str, Any]) -> dict[str, str]:
    association: dict[str, str] = {}
    for key in _BEAD_ASSOCIATION_KEYS:
        value = meta.get(key)
        if isinstance(value, str) and value.strip():
            association[key] = value.strip()
    return association


def _read_agent_meta(artifacts_dir: str) -> dict[str, Any] | None:
    try:
        with open(
            os.path.join(artifacts_dir, "agent_meta.json"), encoding="utf-8"
        ) as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _apply_recovery_lineage_metadata(agent_meta: dict[str, Any]) -> None:
    """Persist keep-work recovery lineage on a strict recovery successor.

    The preparation seam transports ``{hijack_id, from_rung, to_rung,
    predecessor}`` through ``SASE_HIJACK_RECOVERY_LINEAGE``; the child boot
    records it here so settlement and waits can follow the recovery chain.
    Fresh child metadata never carries the predecessor's verification
    receipts or declarations: those stay with their original turn.

    ``hijack_lineage`` is the established canonical key the escalation
    walk and recovery preview read; ``recovery_lineage`` is its historical
    alias. Both carry the same payload until every reader is audited.
    """
    from sase.agent.hijack.recovery_successor import (
        HIJACK_LINEAGE_META_KEY,
        NON_INHERITABLE_VERDICT_KEYS,
        RECOVERY_LINEAGE_ENV,
        RECOVERY_LINEAGE_META_KEY,
        decode_recovery_lineage,
    )

    raw = os.environ.get(RECOVERY_LINEAGE_ENV)
    if not raw:
        return
    for key in NON_INHERITABLE_VERDICT_KEYS:
        agent_meta.pop(key, None)
    payload = decode_recovery_lineage(raw).as_dict()
    agent_meta[HIJACK_LINEAGE_META_KEY] = dict(payload)
    agent_meta[RECOVERY_LINEAGE_META_KEY] = dict(payload)


def _apply_agent_tab_directive(
    agent_meta: dict[str, Any],
    directives: PromptDirectives,
) -> None:
    """Apply the ``%tab`` directive after preserved metadata is merged."""
    tab = getattr(directives, "agent_tab", None)
    explicit_default = bool(getattr(directives, "agent_tab_explicit_default", False))
    if tab:
        agent_meta["agent_tab"] = tab
        agent_meta["agent_tab_source"] = "prompt"
    elif explicit_default:
        agent_meta.pop("agent_tab", None)
        agent_meta.pop("agent_tab_source", None)


def _read_parent_agent_meta(
    agent_session_attach_plan: AgentSessionAttachLaunchPlan,
) -> dict[str, Any] | None:
    meta_path = os.path.join(
        agent_session_attach_plan.parent_artifacts_dir, "agent_meta.json"
    )
    try:
        with open(meta_path, encoding="utf-8") as f:
            parent_meta = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return parent_meta if isinstance(parent_meta, dict) else None


def _apply_queue_roles(
    agent_meta: dict[str, Any],
    inputs: AgentMetadataInputs,
    *,
    own: Mapping[str, Any],
    agent_session_attach_plan: AgentSessionAttachLaunchPlan | None,
) -> None:
    """Start with the role lines of the turn before, and add this prompt's.

    A new attempt at a turn was also handed the lines of the attempt before it.
    A re-exec already recorded them all, so it starts with its own record.
    """
    inherited = read_queue_roles(inputs.preserved)
    if not inherited:
        if agent_session_attach_plan is not None:
            inherited = read_queue_roles(_predecessor_record(agent_session_attach_plan))
        inherited = merge_queue_roles(inherited, inputs.queue_roles)
    queue_roles = merge_queue_roles(inherited, dict(own))
    if queue_roles:
        agent_meta[QUEUE_ROLES_KEY] = queue_roles


def _apply_queue_weight(
    agent_meta: dict[str, Any],
    inputs: AgentMetadataInputs,
    *,
    prompt_weight: float | None,
    prompt_role: str | None,
    agent_session_attach_plan: AgentSessionAttachLaunchPlan | None,
) -> None:
    """Stamp the turn's weight, weight role, and claim after role selection."""
    preserved = inputs.preserved
    grant = inputs.role_grant
    takes_role_capacity = grant is None and not has_typed_capacity(agent_meta)
    if not takes_role_capacity:
        # A re-exec can bring along the limit that the role set before.
        agent_meta.pop(ROLE_CAPACITY_KEY, None)
    if grant is not None:
        agent_meta[ROLE_GRANT_KEY] = grant
        prompt_weight = grant["weight"]
    elif (
        preserved.get(AGENT_ROLE_KEY)
        and "queue_weight" in preserved
        and prompt_weight
        in (
            None,
            preserved.get("queue_weight"),
        )
    ):
        # A re-exec continues a turn whose weight is settled.
        return
    if prompt_weight is None and preserved.get("queue_weight_explicit") is True:
        prompt_weight = preserved.get("queue_weight")

    host_composed = bool(
        agent_session_attach_plan is not None
        and getattr(agent_session_attach_plan, "host_composed", False)
    )
    turn_role = (
        inputs.agent_role
        or preserved.get(AGENT_ROLE_KEY)
        or session_weight_role(agent_session_role_value(agent_meta))
    )
    if turn_role is None and agent_session_attach_plan is None:
        # Only a new epic worker starts its role here. The bead ids that a
        # continuation carries say what the work is for, not who does it.
        turn_role = epic_weight_role(agent_meta)
    turn_role = choose_turn_role(turn_role, prompt_role)
    if grant is not None:
        turn_role = grant["role"]

    predecessor = (
        _queue_weight_predecessor(agent_session_attach_plan)
        if agent_session_attach_plan is not None
        else None
    )
    resolved = resolve_turn_queue_weight(
        predecessor=predecessor,
        turn_role=turn_role,
        prompt_weight=prompt_weight,
        project=inputs.project_name,
        queue_roles=agent_meta.get(QUEUE_ROLES_KEY),
        borrowed_role=grant is not None,
        urgency=turn_urgency(agent_meta, urgency_config().table),
    )
    if resolved.source == "default" and not turn_role and "queue_weight" in preserved:
        # Upgrading an already queued turn without a role keeps its request.
        agent_meta[AGENT_ROLE_KEY] = resolved.role
        stamp_role_capacity(agent_meta, resolved if takes_role_capacity else None)
        return
    # A person who attaches to a running session with another weight still gets
    # the conflict from admission. The host has no one to show it to.
    # Taking another role is not such a weight, even at the default one.
    may_own_claim = (
        host_composed
        or grant is not None
        or resolved.source in ("role_line", "role", "default")
    )
    stamp_turn_queue_weight(
        agent_meta,
        resolved,
        predecessor=predecessor,
        own_claim_key=inputs.artifacts_timestamp if may_own_claim else None,
        takes_role_capacity=takes_role_capacity,
    )


def _predecessor_record(
    agent_session_attach_plan: AgentSessionAttachLaunchPlan,
) -> dict[str, Any] | None:
    record: dict[str, Any] | None = None
    if getattr(agent_session_attach_plan, "host_composed", False):
        # The attach parent is the session's first turn, not the one before.
        record = _read_agent_meta(
            _host_composed_predecessor_dir(agent_session_attach_plan)
        )
    if record is None:
        record = _read_parent_agent_meta(agent_session_attach_plan)
    return record


def _queue_weight_predecessor(
    agent_session_attach_plan: AgentSessionAttachLaunchPlan,
) -> dict[str, Any]:
    """Return the record that this turn continues, or ``{}`` when none is readable.

    The weight, its role, and the claim all come from this one record. Its own
    ``agent_meta.json`` (rather than a live scan) keeps the claim's owner key
    known once a ``capacity_only`` runner-slot scan drops the directory of a
    predecessor that is done.
    """
    record = _predecessor_record(agent_session_attach_plan)
    if record is None:
        return {}
    if record.get("queue_weight_invalid") is True:
        raise RuntimeError(
            invalid_queue_weight_message(
                "agent-session predecessor metadata", record.get("queue_weight")
            )
        )
    return record


def _parent_clan_launch_tribe(
    agent_session_attach_plan: AgentSessionAttachLaunchPlan,
) -> str | None:
    """Return the tribe the parent's launch declared for the clan both are in.

    A parent from the same launch batch may not have written its metadata yet,
    so the launcher's own record of it comes first.
    """
    from sase.agent.clan_membership import AGENT_CLAN_TRIBE_FIELD, clan_tribe_name

    planned = getattr(agent_session_attach_plan, "parent_agent_clan_tribe", None)
    if planned:
        return clan_tribe_name(planned)
    parent_meta = _read_parent_agent_meta(agent_session_attach_plan) or {}
    return clan_tribe_name(parent_meta.get(AGENT_CLAN_TRIBE_FIELD))


def _qualify_agent_identity_metadata(agent_meta: dict[str, Any]) -> None:
    """Normalize newly written identity and relationship fields once."""
    from sase.core.agent_identity_facade import (
        AgentIdentitySnapshot,
        normalize_owned_agent_name,
    )

    identity = AgentIdentitySnapshot.current()
    for key in ("name", "workflow_name", AGENT_SESSION_KEY, "agent_clan"):
        value = agent_meta.get(key)
        if isinstance(value, str) and value:
            agent_meta[key] = normalize_owned_agent_name(value, identity)
    wait_for = agent_meta.get("wait_for")
    if isinstance(wait_for, list):
        agent_meta["wait_for"] = [
            value
            if not isinstance(value, str) or value.startswith("@")
            else normalize_owned_agent_name(value, identity)
            for value in wait_for
        ]


def _add_agent_session_metadata(
    agent_meta: dict[str, Any],
    agent_session_attach_plan: AgentSessionAttachLaunchPlan,
) -> None:
    from sase.agent.agent_session_attach import promote_agent_session_parent_for_attach
    from sase.plan_chain import PLAN_CHAIN_PARENT_TIMESTAMP_FIELD

    promote_agent_session_parent_for_attach(agent_session_attach_plan)
    agent_meta["name"] = agent_session_attach_plan.agent_name
    agent_meta["workflow_name"] = agent_session_attach_plan.parent_base
    agent_meta["role_suffix"] = agent_session_attach_plan.role_suffix
    agent_meta["parent_timestamp"] = agent_session_attach_plan.parent_timestamp
    agent_meta[PLAN_CHAIN_PARENT_TIMESTAMP_FIELD] = (
        agent_session_attach_plan.parent_timestamp
    )
    set_agent_session_fields(
        agent_meta,
        session=agent_session_attach_plan.parent_base,
        role=agent_session_attach_plan.agent_session_role,
    )
    claimed_workspace_num = agent_meta.get("workspace_num")
    run_has_claimed_workspace = (
        isinstance(claimed_workspace_num, int) and claimed_workspace_num > 0
    )
    if agent_session_attach_plan.parent_workspace_dir and not run_has_claimed_workspace:
        agent_meta["workspace_dir"] = agent_session_attach_plan.parent_workspace_dir
    if (
        agent_session_attach_plan.parent_workspace_num is not None
        and not run_has_claimed_workspace
    ):
        agent_meta["workspace_num"] = agent_session_attach_plan.parent_workspace_num
    if agent_session_attach_plan.parent_cl_name:
        agent_meta["patch_name"] = agent_session_attach_plan.parent_cl_name
        agent_meta["changespec_name"] = agent_session_attach_plan.parent_cl_name
        agent_meta["cl_name"] = agent_session_attach_plan.parent_cl_name
    if agent_session_attach_plan.parent_agent_clan:
        from sase.agent.clan_membership import (
            AGENT_CLAN_FIELD,
            AGENT_CLAN_GENERATION_FIELD,
            AGENT_CLAN_TRIBE_FIELD,
        )

        agent_meta[AGENT_CLAN_FIELD] = agent_session_attach_plan.parent_agent_clan
        launch_tribe = _parent_clan_launch_tribe(agent_session_attach_plan)
        if launch_tribe is not None:
            agent_meta[AGENT_CLAN_TRIBE_FIELD] = launch_tribe
        if agent_session_attach_plan.parent_agent_clan_generation:
            agent_meta[AGENT_CLAN_GENERATION_FIELD] = (
                agent_session_attach_plan.parent_agent_clan_generation
            )
    _inherit_session_root_tab(agent_meta, agent_session_attach_plan)


def _inherit_session_root_tab(
    agent_meta: dict[str, Any],
    agent_session_attach_plan: AgentSessionAttachLaunchPlan,
) -> None:
    """Copy the session root's stored tab into the child meta."""
    root_tab = session_root_tab(agent_session_attach_plan)
    if root_tab:
        # Only fill when the child does not already carry an explicit tab;
        # an explicit matching tab was validated upstream.
        if not agent_meta.get("agent_tab"):
            agent_meta["agent_tab"] = root_tab
            agent_meta["agent_tab_source"] = "prompt"


def _add_clan_metadata(
    agent_meta: dict[str, Any],
    *,
    directives: PromptDirectives,
    agent_name: str | None,
    clan_membership_plan: ClanMembershipPlan,
) -> None:
    from sase.agent.clan_membership import (
        AGENT_CLAN_FIELD,
        AGENT_CLAN_GENERATION_FIELD,
        AGENT_CLAN_MEMBERS_FIELD,
        AGENT_CLAN_TRIBE_FIELD,
        ClanMembershipError,
    )

    clan_prefix = f"{clan_membership_plan.clan_name}."
    if (
        not agent_name
        or not agent_name.startswith(clan_prefix)
        or not agent_name.removeprefix(clan_prefix)
    ):
        raise ClanMembershipError(
            f"Agent '{agent_name or ''}' cannot join clan "
            f"'{clan_membership_plan.clan_name}': clan members must use "
            f"the '{clan_prefix}<suffix>' hood"
        )
    agent_meta[AGENT_CLAN_FIELD] = clan_membership_plan.clan_name
    agent_meta[AGENT_CLAN_GENERATION_FIELD] = clan_membership_plan.generation
    if clan_membership_plan.members:
        agent_meta[AGENT_CLAN_MEMBERS_FIELD] = list(clan_membership_plan.members)
    if clan_membership_plan.tribe:
        agent_meta[AGENT_CLAN_TRIBE_FIELD] = clan_membership_plan.tribe
    if directives.clan_tribe:
        agent_meta["clan_tribe"] = directives.clan_tribe
