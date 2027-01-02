"""Agent metadata and follow-up artifact helpers."""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from sase.artifacts import create_artifacts_directory
from sase.axe.agent_meta import write_agent_meta_atomic
from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_REQUEST_FIELD,
    apply_followup_commit_expectation,
    recorded_commit_expectation_request,
)
from sase.axe.queue_weight_stamp import (
    choose_turn_role,
    current_turn_record,
    session_weight_role,
    stamp_turn_queue_weight,
)
from sase.axe.runner_boot_meta import (
    copy_runner_boot_meta,
    restamp_hijack_capability,
)
from sase.core.agent_artifact_index_lifecycle import (
    update_agent_artifact_index_for_marker_mutation,
)
from sase.core.agent_launch_facade import reserve_launch_timestamp_batch
from sase.core.process_identity import process_identity_token
from sase.core.runner_slots import (
    resolve_turn_queue_weight,
)
from sase.core.runner_slots.queue_roles import QUEUE_ROLES_KEY, merge_queue_roles
from sase.core.runner_slots.urgency import (
    turn_urgency,
    turn_urgency_level,
    urgency_config,
)
from sase.core.runner_slots.role_grant import (
    queued_role_grant,
)
from sase.plan_chain import (
    PLAN_CHAIN_PARENT_TIMESTAMP_FIELD,
    agent_session_base,
    agent_session_role_for_suffix,
    agent_session_role_value,
    agent_session_value,
    canonical_plan_chain_suffix,
    is_plan_chain_artifact_meta,
    set_agent_session_fields,
)

_logger = logging.getLogger(__name__)


def _explicit_autonomy_selection_from_relationships(
    relationships: dict[str, Any] | None,
) -> str | None:
    """Return the agent-authored ``%auto`` selection for a successor, if any.

    :func:`continue_as_successor` extracts the successor prompt's ``%auto``
    (``""`` for bare, ``"manual"`` for explicit ``:manual``/``:off``) and
    stashes it under ``autonomy_explicit_selection`` so structural
    inheritance can narrow under agent semantics. Absence gives None (pure
    inherit). Non-string values fail closed to None.
    """
    if not isinstance(relationships, dict):
        return None
    raw = relationships.get("autonomy_explicit_selection")
    return raw if isinstance(raw, str) else None


def _inherit_autonomy_record(
    followup_meta: dict[str, Any],
    base_meta: dict[str, Any],
    relationships: dict[str, Any] | None,
) -> None:
    """Seed *followup_meta* with the predecessor's live autonomy record.

    Host-composed successors inherit structurally through core
    ``autonomy_inherit``: profile, selection, policy, and ``last`` carry
    over with ``source: inherited``. The predecessor is *base_meta* (callers
    seed it from live disk, e.g. :func:`live_plan_successor_meta` or the
    interrupted-phase live read); when it carries no record, a relationship
    ``autonomy`` dict is accepted as the predecessor so the legacy
    plan-chain path keeps working. An explicit ``%auto`` selection stashed
    by :func:`continue_as_successor` narrows under agent semantics; a
    refused widening keeps the inherited record and is noted in the run
    log. An unreadable predecessor never adopts a wider authored policy:
    it fails closed to manual. Other failures fail closed to a manual
    record so a successor never inherits a half-written state.
    """
    from sase.autonomy.record import (
        apply_record_meta_patch,
        autonomy_inherit_record,
        read_record,
        resolve_selection,
    )

    predecessor: dict[str, Any] | None = read_record(base_meta)
    if predecessor is None and isinstance(relationships, dict):
        candidate = relationships.get("autonomy")
        if isinstance(candidate, dict) and candidate:
            predecessor = dict(candidate)
    if predecessor is None:
        # No %auto state to inherit: persist a manual record so every
        # successor reads through one code path.
        try:
            manual = resolve_selection(None, source="inherited")
        except Exception:
            return
        try:
            apply_record_meta_patch(followup_meta, manual)
        except Exception:
            followup_meta["autonomy"] = manual
        return
    explicit_selection = _explicit_autonomy_selection_from_relationships(relationships)
    predecessor_name = base_meta.get("name")
    if not isinstance(predecessor_name, str):
        predecessor_name = ""
    try:
        outcome = autonomy_inherit_record(
            predecessor,
            predecessor_name=predecessor_name,
            explicit_selection=explicit_selection,
            actor_kind="host",
        )
    except Exception:
        return
    record = outcome.get("record")
    if not isinstance(record, dict) or not record:
        return
    if outcome.get("status") == "refused" and explicit_selection is not None:
        import logging as _logging

        _logging.getLogger(__name__).info(
            "autonomy widening refused for in-process successor of %s: %s",
            predecessor_name or "predecessor",
            outcome.get("reason", ""),
        )
    try:
        apply_record_meta_patch(followup_meta, record)
    except Exception:
        followup_meta["autonomy"] = record


def append_meta_list_field(artifacts_dir: str, key: str, value: Any) -> None:
    """Read agent_meta.json, append *value* to the list at *key*, and write back."""
    meta_path = os.path.join(artifacts_dir, "agent_meta.json")
    try:
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
        existing = meta.get(key)
        if isinstance(existing, list):
            existing.append(value)
        else:
            meta[key] = [value]
        write_agent_meta_atomic(
            artifacts_dir,
            meta,
            create_parents=False,
            index_updater=update_agent_artifact_index_for_marker_mutation,
        )
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass


def update_meta_field(artifacts_dir: str, key: str, value: Any) -> None:
    """Read agent_meta.json, set a single key, and write it back."""
    meta_path = os.path.join(artifacts_dir, "agent_meta.json")
    try:
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
        meta[key] = value
        write_agent_meta_atomic(
            artifacts_dir,
            meta,
            create_parents=False,
            index_updater=update_agent_artifact_index_for_marker_mutation,
        )
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass


def update_meta_fields(
    artifacts_dir: str,
    fields: dict[str, Any],
    *,
    remove_keys: Sequence[str] = (),
) -> None:
    """Read agent_meta.json, set/remove multiple keys, and write back once."""
    if not fields and not remove_keys:
        return
    meta_path = os.path.join(artifacts_dir, "agent_meta.json")
    try:
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
        for key in remove_keys:
            meta.pop(key, None)
        meta.update(fields)
        write_agent_meta_atomic(
            artifacts_dir,
            meta,
            create_parents=False,
            index_updater=update_agent_artifact_index_for_marker_mutation,
        )
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass


def update_meta_suffix(artifacts_dir: str, suffix: str) -> None:
    """Read agent_meta.json, set role_suffix, and write it back."""
    canonical_suffix = canonical_plan_chain_suffix(suffix) or suffix
    meta_path = os.path.join(artifacts_dir, "agent_meta.json")
    try:
        with open(meta_path, encoding="utf-8") as f:
            meta = json.load(f)
        meta["role_suffix"] = canonical_suffix
        write_agent_meta_atomic(
            artifacts_dir,
            meta,
            create_parents=False,
            index_updater=update_agent_artifact_index_for_marker_mutation,
        )
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass


def promote_to_workflow(
    artifacts_dir: str,
    base_name: str,
    role_suffix: str,
) -> None:
    """Rename the initial agent into the first plan-chain agent-session member."""
    from sase.agent._agent_session_promotion import (
        normalized_agent_session_root_role_suffix,
        promote_agent_to_agent_session,
    )

    promote_agent_to_agent_session(
        artifacts_dir,
        base_name,
        root_role_suffix=normalized_agent_session_root_role_suffix(role_suffix),
    )


def create_followup_artifacts(
    project_name: str,
    base_meta: dict[str, Any],
    suffix: str,
    prev_artifacts_timestamp: str,
    *,
    workspace_num: int | None = None,
    agent_name_override: str | None = None,
    workflow_name: str | None = None,
    agent_session_role: str | None = None,
    relationships: dict[str, Any] | None = None,
    stamp_creating_process: bool = True,
    prev_artifacts_dir: str | None = None,
    timestamp: str | None = None,
    prompt_queue_weight: float | None = None,
    prompt_role: str | None = None,
    prompt_queue_roles: Mapping[str, Any] | None = None,
    prompt_urgency: int | None = None,
    takes_role_capacity: bool = True,
) -> str:
    """Create a new timestamped artifacts directory for a follow-up agent.

    Inherits metadata fields from the previous agent's meta and adds
    role_suffix and parent_timestamp.

    ``stamp_creating_process`` records this process's pid on both
    ``agent_meta.json`` and ``workflow_state.json``. Agent-session-turn
    members (gates, monitors) pass ``False``: they are not this process.

    ``prompt_queue_weight`` is the ``%q(w=...)`` of the follow-up's own prompt,
    ``prompt_role`` its ``%role``, and ``prompt_queue_roles`` its
    ``%queue(..., role=...)`` lines. ``prompt_urgency`` is its ``%urgency``, and
    without one the level of the turn before stays in force. ``takes_role_capacity`` is false for a
    gate, a monitor, or a prompt that types a limit: none runs under the limit
    that its role sets.
    A follow-up in this process that weighs more than the turn before it gets no
    ``run_started_at``: the execution loop admits it first.
    """
    reserved_timestamp = timestamp or reserve_launch_timestamp_batch(1)[0]
    new_artifacts_dir = create_artifacts_directory(
        "ace-run",
        project_name=project_name,
        timestamp=reserved_timestamp,
    )
    canonical_suffix = canonical_plan_chain_suffix(suffix) or suffix

    followup_meta: dict[str, Any] = {}
    creator_pid: int | None = os.getpid() if stamp_creating_process else None
    if creator_pid is not None:
        followup_meta["pid"] = creator_pid
        followup_meta["process_identity"] = process_identity_token(creator_pid)
    for key in (
        "model",
        "llm_provider",
        "model_alias_overrides",
        "vcs_provider",
        # Starter VCS workflow type plus ref, so turn follow-up can emit
        # the same SASE_<VCS>_PRE_ALLOCATED env the original launch used.
        "vcs_ref",
        # Inherit the workspace the parent ran in: follow-up agents run in the
        # same workspace, and persisting it lets the TUI resolve the live diff
        # directly from agent_meta.json instead of re-deriving the path.
        "workspace_dir",
        "name",
        "patch_name",
        "changespec_name",
        "cl_name",
        "bead_id",
        "sdd_plan_path",
        "epic_plan_ref",
        "plan_committed",
        "epic_bead_id",
        "phase_bead_id",
        "tribe",
        # The next turn is still a member of the clan its session started in.
        "agent_clan_tribe",
    ):
        if base_meta.get(key):
            followup_meta[key] = base_meta[key]
    if not followup_meta.get("bead_id") and prev_artifacts_dir:
        from sase.axe.agent_meta import read_live_agent_meta

        live_bead_id = read_live_agent_meta(prev_artifacts_dir).get("bead_id")
        if isinstance(live_bead_id, str) and live_bead_id.strip():
            followup_meta["bead_id"] = live_bead_id
    raw_reasoning_effort = base_meta.get("reasoning_effort")
    if isinstance(raw_reasoning_effort, str) and raw_reasoning_effort:
        from sase.llm_provider.registry import honoured_reasoning_effort

        raw_provider = base_meta.get("llm_provider")
        raw_model = base_meta.get("model")
        inherited_effort = honoured_reasoning_effort(
            raw_provider if isinstance(raw_provider, str) else None,
            raw_reasoning_effort,
            model=raw_model if isinstance(raw_model, str) else None,
        )
        if inherited_effort:
            followup_meta["reasoning_effort"] = inherited_effort
    if agent_name_override is not None:
        followup_meta["name"] = agent_name_override
    if workflow_name is not None:
        followup_meta["workflow_name"] = workflow_name
    # Follow-up agents (successors, gate-turn members, retries created
    # in-process) always run agent-written prompts: they are generated,
    # never human-typed. The surface that launched the lineage is kept.
    copy_runner_boot_meta(base_meta, followup_meta)
    followup_meta["prompt_origin"] = "generated"
    surface = followup_meta.get("prompt_source_surface")
    if not isinstance(surface, str) or not surface.strip():
        followup_meta["prompt_source_surface"] = "unknown"
    restamp_hijack_capability(followup_meta)
    followup_meta["role_suffix"] = canonical_suffix
    base_session = agent_session_value(base_meta)
    agent_session_name = (
        workflow_name
        or (str(base_session) if base_session else None)
        or agent_session_base(agent_name_override)
    )
    resolved_role = agent_session_role or agent_session_role_for_suffix(
        canonical_suffix
    )
    set_agent_session_fields(
        followup_meta,
        session=agent_session_name if agent_session_name else None,
        role=resolved_role if resolved_role else None,
    )
    # This follow-up always continues the predecessor's own serial lineage, so
    # at an equal weight its durable claim owner carries forward too, surviving
    # even if the predecessor later becomes done and drops out of a
    # `capacity_only` scan.
    weight_predecessor: Mapping[str, Any] = base_meta
    if stamp_creating_process and prev_artifacts_dir:
        weight_predecessor = current_turn_record(prev_artifacts_dir, base_meta)
    queue_roles = merge_queue_roles(
        weight_predecessor.get(QUEUE_ROLES_KEY), prompt_queue_roles
    )
    if queue_roles:
        followup_meta[QUEUE_ROLES_KEY] = queue_roles
    followup_meta.update(turn_urgency_level(prompt_urgency, weight_predecessor))
    turn_role = choose_turn_role(session_weight_role(resolved_role), prompt_role)
    grant = queued_role_grant(relationships)
    if grant is not None:
        # The turn before asked for this role, at this weight.
        turn_role = grant["role"]
        prompt_queue_weight = grant["weight"]
    queue_weight = resolve_turn_queue_weight(
        predecessor=weight_predecessor,
        turn_role=turn_role,
        prompt_weight=prompt_queue_weight,
        same_process=stamp_creating_process,
        project=project_name,
        queue_roles=queue_roles,
        borrowed_role=grant is not None,
        urgency=turn_urgency(
            {**followup_meta, **(relationships or {})}, urgency_config().table
        ),
    )
    stamp_turn_queue_weight(
        followup_meta,
        queue_weight,
        predecessor=weight_predecessor,
        own_claim_key=os.path.basename(new_artifacts_dir.rstrip("/")),
        takes_role_capacity=takes_role_capacity and grant is None,
    )
    followup_meta["parent_timestamp"] = prev_artifacts_timestamp
    if is_plan_chain_artifact_meta(followup_meta):
        followup_meta[PLAN_CHAIN_PARENT_TIMESTAMP_FIELD] = prev_artifacts_timestamp
    if workspace_num is not None:
        followup_meta["workspace_num"] = workspace_num
    if not (stamp_creating_process and queue_weight.acquires_claim):
        followup_meta["run_started_at"] = datetime.now(UTC).isoformat()
    if relationships:
        for key, value in relationships.items():
            # Autonomy rides structural inheritance below, never a verbatim
            # relationship copy: a stale ``approve``-only copy loses the
            # argument and widens/narrows the successor.
            if key in (
                "approve",
                "auto_approve_plan_action",
                "auto_approve_argument",
                "plan",
                "autonomy",
                "autonomy_explicit_selection",
                # A launch request stamps below; it is never metadata.
                COMMIT_EXPECTATION_REQUEST_FIELD,
            ):
                continue
            if value or (isinstance(value, bool) and value is not None):
                followup_meta[key] = value
    _inherit_autonomy_record(followup_meta, base_meta, relationships)
    apply_followup_commit_expectation(
        followup_meta,
        base_meta,
        agent_session_role=agent_session_role_value(followup_meta),
        predecessor=(
            _clean_metadata_name(base_meta.get("name")) or prev_artifacts_timestamp
        ),
        request=recorded_commit_expectation_request(
            (relationships or {}).get(COMMIT_EXPECTATION_REQUEST_FIELD)
        ),
    )

    write_agent_meta_atomic(new_artifacts_dir, followup_meta, update_index=False)

    # Write initial workflow_state.json so the TUI can merge follow-up agents
    # as WORKFLOW entries immediately, before WorkflowExecutor overwrites it.
    initial_state: dict[str, object] = {
        "workflow_name": "run",
        "status": "running",
        "current_step_index": 0,
        "steps": [],
        "context": {"cl_name": followup_meta.get("name", "")},
        "artifacts_dir": new_artifacts_dir,
        "appears_as_agent": True,
    }
    if creator_pid is not None:
        initial_state["pid"] = creator_pid
        initial_state["process_identity"] = followup_meta["process_identity"]
    else:
        initial_state["pid"] = None
    with open(
        os.path.join(new_artifacts_dir, "workflow_state.json"), "w", encoding="utf-8"
    ) as f:
        json.dump(initial_state, f, indent=2)

    update_agent_artifact_index_for_marker_mutation(new_artifacts_dir)
    workspace_dir = followup_meta.get("workspace_dir")
    _seed_followup_commit_finalizer_baseline(
        new_artifacts_dir,
        prev_artifacts_dir=prev_artifacts_dir,
        workspace_dir=workspace_dir if isinstance(workspace_dir, str) else None,
        workspace_num=workspace_num,
        project_name=project_name,
        predecessor_name=_clean_metadata_name(base_meta.get("name")),
        successor_name=_clean_metadata_name(followup_meta.get("name")),
        parent_workspace_dir=_clean_metadata_name(base_meta.get("workspace_dir")),
    )
    return new_artifacts_dir


def _seed_followup_commit_finalizer_baseline(
    new_artifacts_dir: str,
    *,
    prev_artifacts_dir: str | None,
    workspace_dir: str | None,
    workspace_num: int | None,
    project_name: str,
    predecessor_name: str | None,
    successor_name: str | None,
    parent_workspace_dir: str | None,
) -> None:
    """Transfer finalizer responsibility and bind the workspace baseline.

    In-process follow-ups get a new artifacts directory that would otherwise
    have no ``main`` run-start record. Best-effort: never raises.
    """
    try:
        from sase.llm_provider.commit_finalizer_baseline import (
            bind_run_start_baseline_to_workspace,
            capture_dirty_baseline,
        )
        from sase.llm_provider.commit_finalizer_inheritance import (
            inherit_commit_finalizer_responsibility,
        )

        baseline_ready = inherit_commit_finalizer_responsibility(
            parent_artifacts_dir=prev_artifacts_dir,
            child_artifacts_dir=new_artifacts_dir,
            predecessor_name=predecessor_name,
            successor_name=successor_name,
            project_name=project_name,
            parent_workspace_dir=parent_workspace_dir,
            child_workspace_dir=workspace_dir,
            workspace_num=workspace_num,
        )
        if workspace_dir and workspace_dir.strip():
            if baseline_ready:
                bind_run_start_baseline_to_workspace(
                    workspace_dir.strip(),
                    new_artifacts_dir,
                    inherited=True,
                )
            else:
                capture_dirty_baseline(workspace_dir.strip(), new_artifacts_dir)
    except Exception:
        _logger.warning(
            "Failed to seed follow-up commit finalizer baseline",
            exc_info=True,
        )


def _clean_metadata_name(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None
