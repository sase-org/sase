"""Preserved and epic-work metadata for run-agent directives."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sase.axe._run_agent_directive_metadata_shared import (
    invalid_queue_weight_message,
)
from sase.axe.queue_weight_stamp import RUNNER_CLAIM_OWNER_KEY
from sase.axe.run_agent_directive_metadata_inputs import (
    EPIC_WORK_ENV_METADATA_NAMES,
)
from sase.axe.runner_boot_meta import copy_runner_boot_meta
from sase.bead.work import SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV
from sase.core.runner_slots import (
    AGENT_ROLE_KEY,
    recorded_agent_role,
    valid_queue_weight,
)
from sase.core.runner_slots.queue_roles import QUEUE_ROLES_KEY, read_queue_roles
from sase.core.runner_slots.urgency import picked_urgency, read_urgency_level
from sase.core.runner_slots.role_capacity import (
    ROLE_CAPACITY_KEY,
    read_role_capacity,
)
from sase.core.runner_slots.role_grant import (
    ROLE_GRANT_KEY,
    queued_role_grant,
    without_role_grant,
)
from sase.plan_chain import (
    AGENT_SESSION_KEY,
    AGENT_SESSION_PARALLEL_KEY,
    AGENT_SESSION_ROLE_KEY,
    agent_session_parallel_value,
    agent_session_role_value,
    agent_session_value,
)

if TYPE_CHECKING:
    from sase.agent.agent_session_attach import AgentSessionAttachLaunchPlan


def preserved_agent_metadata(artifacts_dir: str) -> dict[str, Any]:
    """Preserve durable launch metadata across a runner re-exec."""
    try:
        with open(
            os.path.join(artifacts_dir, "agent_meta.json"), encoding="utf-8"
        ) as f:
            existing_meta = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    if not isinstance(existing_meta, dict):
        return {}
    preserved: dict[str, Any] = {}
    grant = queued_role_grant(existing_meta)
    if grant is not None:
        # This turn waits in the queue as the role, so it still starts as it.
        preserved[ROLE_GRANT_KEY] = grant
    else:
        # A turn that grew before it was cut off starts again at its own weight.
        existing_meta = without_role_grant(existing_meta)
    if isinstance(existing_meta.get("monitor_hijack_id"), str):
        for key in (
            "monitor_hijack_id",
            "monitor_hijack_recovery_ref",
            "monitor_hijack_boundary_outcome",
            "monitor_hijack_state",
            "monitor_followup_outcome",
            "monitor_settled",
            "monitor_state",
        ):
            if key in existing_meta:
                preserved[key] = existing_meta[key]
    for key in (
        "wait_completed_at",
        "sdd_plan_path",
        "epic_plan_ref",
        "epic_plan_snapshot",
        "epic_bead_id",
        "phase_bead_id",
        "bead_id",
        "model",
        "llm_provider",
        "reasoning_effort",
        "model_alias",
        "model_alias_origin",
        RUNNER_CLAIM_OWNER_KEY,
    ):
        value = existing_meta.get(key)
        if isinstance(value, str) and value:
            preserved[key] = value
    role = recorded_agent_role(existing_meta)
    if role:
        preserved[AGENT_ROLE_KEY] = role
    queue_roles = read_queue_roles(existing_meta)
    if queue_roles:
        preserved[QUEUE_ROLES_KEY] = queue_roles
    # A level picked while the turn waited still counts after a re-exec.
    preserved.update(picked_urgency(existing_meta) or read_urgency_level(existing_meta))
    role_capacity = existing_meta.get(ROLE_CAPACITY_KEY)
    if grant is None and read_role_capacity(role_capacity) is not None:
        preserved[ROLE_CAPACITY_KEY] = dict(role_capacity)
    model_alias_trail = existing_meta.get("model_alias_trail")
    if isinstance(model_alias_trail, list) and all(
        isinstance(item, str) and item for item in model_alias_trail
    ):
        preserved["model_alias_trail"] = model_alias_trail
    for key in ("model_alias_reservation", "model_pacing"):
        record = existing_meta.get(key)
        if isinstance(record, dict):
            preserved[key] = dict(record)
    # Boot keys survive a refresh re-exec: the refreshed pass re-extracts
    # directives into a rebuilt record, and these keys must ride along. A
    # refreshed bootstrap already overwrote them with the new image's own
    # values before this runs.
    copy_runner_boot_meta(existing_meta, preserved)
    lifecycle_phase = existing_meta.get("lifecycle_phase")
    if isinstance(lifecycle_phase, str) and lifecycle_phase:
        preserved["lifecycle_phase"] = lifecycle_phase
    lifecycle_phase_at = existing_meta.get("lifecycle_phase_at")
    if isinstance(lifecycle_phase_at, str) and lifecycle_phase_at:
        preserved["lifecycle_phase_at"] = lifecycle_phase_at
    lifecycle_phases = existing_meta.get("lifecycle_phases")
    if isinstance(lifecycle_phases, list) and all(
        isinstance(item, dict) for item in lifecycle_phases
    ):
        preserved["lifecycle_phases"] = lifecycle_phases
    # A runner re-exec continues the same assignment: keep its stamp.
    from sase.axe.commit_expectation_stamp import preserved_commit_expectation

    preserved.update(preserved_commit_expectation(existing_meta))
    batch_predecessor_context = existing_meta.get("batch_predecessor_context")
    if isinstance(batch_predecessor_context, dict):
        preserved["batch_predecessor_context"] = dict(batch_predecessor_context)
    batch_predecessor_contexts = existing_meta.get("batch_predecessor_contexts")
    if (
        isinstance(batch_predecessor_contexts, list)
        and batch_predecessor_contexts
        and all(isinstance(item, dict) for item in batch_predecessor_contexts)
    ):
        preserved["batch_predecessor_contexts"] = [
            dict(item) for item in batch_predecessor_contexts
        ]
    from sase.agent.bare_wait import coerce_preserved_bare_wait

    bare_wait = coerce_preserved_bare_wait(existing_meta.get("bare_wait"))
    if bare_wait is not None:
        preserved["bare_wait"] = bare_wait
    # Bound wait records are pinned at first launch. Re-execs must reuse
    # them so a current-turn pin cannot move after the waiter is queued.
    for wait_record_key in ("wait_for_artifacts", "wait_for_fork_sources"):
        wait_records = existing_meta.get(wait_record_key)
        if isinstance(wait_records, list) and all(
            isinstance(item, dict) for item in wait_records
        ):
            preserved[wait_record_key] = [dict(item) for item in wait_records]
    # Update-skew auto-restart provenance survives a refresh re-exec so the
    # replacement keeps its "Auto-restarted after sase update …" block.
    auto_restart = existing_meta.get("auto_restart")
    if isinstance(auto_restart, dict):
        preserved["auto_restart"] = dict(auto_restart)
    workspace_num = existing_meta.get("workspace_num")
    if isinstance(workspace_num, int):
        preserved["workspace_num"] = workspace_num
    queue_weight = _existing_queue_weight(existing_meta, source="agent metadata")
    if queue_weight is not None:
        preserved["queue_weight"] = queue_weight
        preserved["queue_weight_explicit"] = (
            existing_meta.get("queue_weight_explicit") is True
        )
    if existing_meta.get("plan_committed") is True:
        preserved["plan_committed"] = True
    vcs_ref = existing_meta.get("vcs_ref")
    if (
        isinstance(vcs_ref, list)
        and len(vcs_ref) == 2
        and all(isinstance(item, str) and item for item in vcs_ref)
    ):
        preserved["vcs_ref"] = vcs_ref
    for key in (
        "agent_clan",
        "agent_clan_generation",
        "agent_clan_tribe",
        "clan_tribe",
        "clan_summary",
    ):
        value = existing_meta.get(key)
        if isinstance(value, str) and value:
            preserved[key] = value
    from sase.agent.clan_membership import AGENT_CLAN_MEMBERS_FIELD, clan_member_names

    clan_members = clan_member_names(existing_meta.get(AGENT_CLAN_MEMBERS_FIELD))
    if clan_members:
        preserved[AGENT_CLAN_MEMBERS_FIELD] = list(clan_members)
    tab_value = existing_meta.get("agent_tab")
    if isinstance(tab_value, str) and tab_value:
        preserved["agent_tab"] = tab_value
    tab_source = existing_meta.get("agent_tab_source")
    if tab_source in {"prompt", "moved"}:
        preserved["agent_tab_source"] = tab_source
    if agent_session_parallel_value(existing_meta) is True:
        for key in (
            AGENT_SESSION_KEY,
            AGENT_SESSION_ROLE_KEY,
            "parent_timestamp",
        ):
            value = (
                agent_session_value(existing_meta)
                if key == AGENT_SESSION_KEY
                else (
                    agent_session_role_value(existing_meta)
                    if key == AGENT_SESSION_ROLE_KEY
                    else existing_meta.get(key)
                )
            )
            if isinstance(value, str) and value:
                preserved[key] = value
        preserved[AGENT_SESSION_PARALLEL_KEY] = True
    try:
        from sase.axe.run_agent_runner_refresh import RUNNER_CODE_REFRESHED_ENV

        refreshed = os.environ.get(RUNNER_CODE_REFRESHED_ENV) == "1"
    except Exception:
        refreshed = False
    if refreshed:
        # Same-agent runner refresh re-exec: the refreshed pass rewrote the
        # prompt from the live record, so the freshly resolved record would
        # lose revision/last/digest/source. Preserve the live full record so
        # A-off then refresh then A-on restores tale. A genuinely new human
        # launch never carries the refreshed marker, so it resolves fresh.
        autonomy = existing_meta.get("autonomy")
        if isinstance(autonomy, dict) and autonomy:
            preserved["autonomy"] = dict(autonomy)
    return preserved


def epic_work_metadata_from_env() -> dict[str, Any]:
    """Consume host-only epic-work launch fields for agent metadata.

    These values describe only the current child. Popping them prevents a
    phase or land agent from accidentally attributing its own nested launches
    to the same epic role. ``SASE_BEAD_ID`` is intentionally left untouched:
    it remains the commit workflow's bead attribution.
    """
    metadata: dict[str, Any] = {}
    for env_name, meta_name in EPIC_WORK_ENV_METADATA_NAMES:
        value = os.environ.pop(env_name, "").strip()
        if value:
            metadata[meta_name] = value
    if "epic_plan_ref" in metadata:
        # Keep the overloaded field for consumers that have not adopted the
        # explicit parent relationship yet. A phase-authored handoff may later
        # replace only this compatibility value.
        metadata["sdd_plan_path"] = metadata["epic_plan_ref"]
        metadata["plan_committed"] = True
    return metadata


def consume_epic_clan_summary_script_from_env() -> str | None:
    """Consume the host-only summary script nominated for this epic member."""
    value = os.environ.pop(SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV, "").strip()
    return value or None


def epic_work_environment_from_metadata(
    agent_meta: Mapping[str, Any],
) -> dict[str, str]:
    """Reconstruct consumed epic-work launch variables from agent metadata."""
    environment: dict[str, str] = {}
    for env_name, meta_name in EPIC_WORK_ENV_METADATA_NAMES:
        value = agent_meta.get(meta_name)
        if isinstance(value, str) and value.strip():
            environment[env_name] = value
    return environment


def export_agent_tab_env(agent_tab: str | None) -> None:
    """Mirror the ``SASE_AGENT_NAME`` export for the presentation-root tab.

    A turn whose root has a named tab runs with ``SASE_AGENT_TAB=<name>`` so
    agent-initiated launches can inherit it. Turns without a stored tab pop
    the variable so a stale parent value never leaks sideways. Spawn-time
    scrubbing of ``SASE_AGENT_*`` stays correct: each child re-derives the
    variable from its own resolved tab at startup.
    """
    if agent_tab:
        os.environ["SASE_AGENT_TAB"] = agent_tab
    else:
        os.environ.pop("SASE_AGENT_TAB", None)


def session_root_tab(
    agent_session_attach_plan: AgentSessionAttachLaunchPlan,
) -> str | None:
    """Return the session root's stored tab, or None for the default tab."""
    parent_dir = agent_session_attach_plan.parent_artifacts_dir
    parent_meta_path = os.path.join(parent_dir, "agent_meta.json")
    try:
        with open(parent_meta_path, encoding="utf-8") as f:
            parent_data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        parent_data = None
    if isinstance(parent_data, dict) and _is_session_root_meta(parent_data):
        value = parent_data.get("agent_tab")
        return value if isinstance(value, str) and value else None
    # Otherwise locate the root member's agent_meta.json from the attach
    # snapshot (the session's first turn, not the named parent).
    try:
        from sase.agent.agent_session_attach import agent_session_snapshot
        from sase.core.agent_identity_facade import current_owner_agent_name_key

        snapshot = agent_session_snapshot(agent_session_attach_plan.parent_project_name)
        parent_key = current_owner_agent_name_key(agent_session_attach_plan.parent_base)

        def _matches(record: Any) -> bool:
            meta = getattr(record, "agent_meta", None)
            if meta is None:
                return False
            for value in (
                getattr(meta, "agent_session", None),
                getattr(meta, "workflow_name", None),
                getattr(meta, "name", None),
            ):
                if isinstance(value, str) and value:
                    try:
                        if current_owner_agent_name_key(value) == parent_key:
                            return True
                    except Exception:  # noqa: BLE001 - best-effort lookup.
                        continue
            return False

        candidates = [
            record for record in getattr(snapshot, "records", []) if _matches(record)
        ]
        if not candidates:
            # Fall back to the attach parent's stored tab.
            if isinstance(parent_data, dict):
                value = parent_data.get("agent_tab")
                return value if isinstance(value, str) and value else None
            return None
        candidates.sort(key=lambda record: str(getattr(record, "timestamp", "")))
        root_dir = str(getattr(candidates[0], "artifact_dir", "") or "")
        if not root_dir:
            return None
        return _read_tab_from_meta_file(os.path.join(root_dir, "agent_meta.json"))
    except Exception:  # noqa: BLE001 - session tab inheritance is best-effort.
        if isinstance(parent_data, dict):
            value = parent_data.get("agent_tab")
            return value if isinstance(value, str) and value else None
        return None


def _existing_queue_weight(meta: Mapping[str, Any], *, source: str) -> float | None:
    if meta.get("queue_weight_invalid") is True:
        raise RuntimeError(
            invalid_queue_weight_message(source, meta.get("queue_weight"))
        )
    if "queue_weight" not in meta:
        return None
    queue_weight = valid_queue_weight(
        meta.get("queue_weight"),
        explicit=meta.get("queue_weight_explicit") is True,
    )
    if queue_weight is None:
        raise RuntimeError(
            invalid_queue_weight_message(source, meta.get("queue_weight"))
        )
    return queue_weight


def _read_tab_from_meta_file(meta_path: str) -> str | None:
    """Return the stored ``agent_tab`` from an ``agent_meta.json`` file."""
    try:
        with open(meta_path, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict):
        return None
    value = data.get("agent_tab")
    return value if isinstance(value, str) and value else None


def _is_session_root_meta(data: dict[str, Any]) -> bool:
    """Return whether an ``agent_meta.json`` payload is a session root."""
    parent_ts = data.get("parent_timestamp")
    if isinstance(parent_ts, str) and parent_ts:
        return False
    # Legacy plan-chain spelling.
    chain_parent = data.get("plan_chain_parent_timestamp")
    if isinstance(chain_parent, str) and chain_parent:
        return False
    return True
