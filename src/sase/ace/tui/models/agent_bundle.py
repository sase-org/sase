"""Serialization and deserialization for Agent instances."""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from datetime import datetime
from typing import Any, cast

from sase.ace.tui.models.agent import Agent, AgentType, LinkedRepoMetadata
from sase.core.agent_identity_facade import (
    AgentOwnerIdentity,
    imported_source_owner_from_mapping,
)
from sase.core.agent_tribe import canonicalize_agent_tribe_metadata

_PROJECTED_RECORD_BUNDLE_FIELDS = frozenset(
    {
        "record_shape",
        "index_record_dir",
        "prompt_step_file_name",
    }
)

# legacy agent-family spelling: pre-rename dismissed bundles carry the
# family-concept Agent field names on the left; new writers emit only the
# agent_session* names on the right. A present new spelling stays
# authoritative. This table is the only place that names the legacy fields.
LEGACY_AGENT_FIELD_NAMES = {
    "agent_family": "agent_session",
    "agent_family_role": "agent_session_role",
    "agent_family_parallel": "agent_session_parallel",
    "is_imported_family_container": "is_imported_agent_session_container",
    "is_remote_family_container": "is_remote_agent_session_container",
    "family_container": "agent_session_container",
    "imported_family_parent_synthetic": "imported_agent_session_parent_synthetic",
    "derived_plan_family_root": "derived_plan_agent_session_root",
}

# Presentation, graph, and index-projection fields that the bundle writer
# must not persist. The cleanup archive DTO uses the same skip set so a new
# Agent field cannot silently vanish on TUI dismissal.
_RUNTIME_ONLY_BUNDLE_FIELDS = (
    frozenset(
        {
            "followup_agents",
            "runtime_children",
            "wait_display_source",
            "status_display_source",
            "agent_session_container",
            "derived_plan_agent_session_root",
            "retry_chain_siblings",
            "attempt_history",
            # Warm presentation state; meta enrichment reloads it from the
            # authoritative on-disk retention record, which cleanup resolves.
            "workspace_retention",
            # Warm presentation state; meta enrichment reloads it from the
            # settled commit_expectation_status.json record.
            "commit_expectation",
            # The capacity refresh looks it up again from the saved level.
            "urgency_view",
            "diff_has_real_edits",
            "live_file_change_hint",
            "linked_file_change_hint",
            "runner_is_live",
            "pid_liveness_unverified",
            "monitor_settling",
            "failure_focus",
            "from_running_claim",
            "is_clan_container",
            "is_imported_agent_session_container",
            "is_remote_agent_session_container",
            "imported_agent_session_parent_synthetic",
            "tree_parent_key",
            "tree_depth",
            "clan_tribes",
            "clan_waves",
            "clan_wave_slot",
            "clan_context",
            "project_display_name",
            "_loaded_from_dismissed_bundle",
            "_dismissed_bundle_path",
            "_archive_read_only",
        }
    )
    | _PROJECTED_RECORD_BUNDLE_FIELDS
)


def _encode_wait_epic_follow(entry: Any) -> Any:
    """Project one ``wait_epic_follows`` entry to a plain JSON-safe dict.

    ``Agent.wait_epic_follows`` holds ``EpicFollowView`` dataclasses, which
    ``json.dumps`` cannot encode. Project each entry to the ten persisted
    fields with tuple values (``epic_ids`` et al.) as lists. Mapping entries
    pass through with the same tuple normalization so already-decoded
    payloads stay stable. Anything else is returned unchanged so it still
    fails loudly at the JSON boundary instead of vanishing.
    """
    if dataclasses.is_dataclass(entry) and not isinstance(entry, type):
        mapping = dataclasses.asdict(entry)
    elif isinstance(entry, Mapping):
        mapping = dict(entry)
    else:
        return entry
    return {
        key: list(value) if isinstance(value, tuple) else value
        for key, value in mapping.items()
    }


def agent_state_to_bundle_dict(agent: Agent) -> dict[str, Any]:
    """Serialize currently-loaded Agent state without hydrating projections.

    Converts AgentType to string and datetime to ISO format string. Callers
    that must persist a list-shaped index projection should hydrate first
    (see :func:`to_bundle_dict`).
    """
    result: dict[str, Any] = {}
    for item in dataclasses.fields(agent):
        if not item.init or item.name in _RUNTIME_ONLY_BUNDLE_FIELDS:
            continue
        value = getattr(agent, item.name)
        if (
            item.name == "parent_timestamp"
            and agent.imported_agent_session_parent_synthetic
        ):
            continue
        if isinstance(value, AgentType):
            value = value.value
        elif isinstance(value, AgentOwnerIdentity):
            value = {
                "username": value.username,
                "machine_name": value.machine_name,
            }
        elif isinstance(value, datetime):
            value = value.isoformat()
        elif (
            isinstance(value, tuple)
            and value
            and isinstance(value[0], LinkedRepoMetadata)
        ):
            value = [dataclasses.asdict(entry) for entry in value]
        elif item.name == "linked_repos" and value == ():
            value = []
        elif item.name == "wait_epic_follows" and isinstance(value, (list, tuple)):
            value = [_encode_wait_epic_follow(entry) for entry in value]
        elif item.name == "wait_turn_bindings" and isinstance(value, (list, tuple)):
            value = [_encode_wait_epic_follow(entry) for entry in value]
        elif item.name == "wait_identity_targets" and isinstance(value, (list, tuple)):
            value = [_encode_wait_epic_follow(entry) for entry in value]
        elif item.name == "bare_wait" and value is not None:
            value = _encode_wait_epic_follow(value)
        elif isinstance(value, list) and value and isinstance(value[0], datetime):
            value = [entry.isoformat() for entry in value]
        elif isinstance(value, dict) and value:
            value = {
                key.isoformat() if isinstance(key, datetime) else key: entry
                for key, entry in value.items()
            }
        elif item.name == "finalizer_status" and value is not None:
            if dataclasses.is_dataclass(value):
                value = dataclasses.asdict(cast(Any, value))
        result[item.name] = value
    return result


def to_bundle_dict(agent: Agent) -> dict[str, Any]:
    """Serialize an Agent to a dict for bundle persistence.

    Converts AgentType to string and datetime to ISO format string.
    """
    if agent.record_shape == "list":
        from ._projected_record import hydrate_projected_agent

        if not hydrate_projected_agent(agent):
            raise ValueError(
                f"cannot persist projected agent bundle without full record: "
                f"{agent.index_record_dir or agent.identity}"
            )

    return agent_state_to_bundle_dict(agent)


def from_bundle_dict(
    data: dict[str, Any],
    *,
    synthesize_missing_name: bool = True,
) -> Agent:
    """Reconstruct an Agent from a bundle dict.

    Uses .get() with defaults for forward-compatibility with new fields.
    """
    data = canonicalize_agent_tribe_metadata(dict(data))

    # Map pre-rename family-concept field names through the named legacy
    # table; a present new spelling stays authoritative.
    for old_name, new_name in LEGACY_AGENT_FIELD_NAMES.items():
        if new_name not in data and old_name in data:
            data[new_name] = data.pop(old_name)
        else:
            data.pop(old_name, None)

    # Map removed AgentType values to RUNNING for backward compatibility
    _LEGACY_AGENT_TYPES = {"fix-hook", "summarize", "mentor", "crs"}
    raw_type = data["agent_type"]
    if raw_type in _LEGACY_AGENT_TYPES:
        agent_type = AgentType.RUNNING
    else:
        agent_type = AgentType(raw_type)
    start_time = data.get("start_time")
    if isinstance(start_time, str):
        start_time = datetime.fromisoformat(start_time)

    kwargs: dict[str, Any] = {
        "agent_type": agent_type,
        "cl_name": data["cl_name"],
        "project_file": data["project_file"],
        "status": data["status"],
        "start_time": start_time,
    }

    # Backward compat: old bundles stored singular datetime fields
    for old, new in (
        ("plan_time", "plan_times"),
        ("feedback_time", "feedback_times"),
        ("questions_time", "questions_times"),
    ):
        if old in data and new not in data:
            raw = data.pop(old)
            if isinstance(raw, str):
                data[new] = [raw]

    # Populate all optional fields from the bundle
    _DATETIME_FIELDS = {
        "run_start_time",
        "wait_start_time",
        "stop_time",
        "code_time",
        "epic_time",
    }
    _DATETIME_LIST_FIELDS = {
        "plan_times",
        "feedback_times",
        "questions_times",
        "retry_times",
    }
    for f in dataclasses.fields(Agent):
        if not f.init:
            continue
        if f.name in kwargs:
            continue
        if f.name in _PROJECTED_RECORD_BUNDLE_FIELDS:
            continue
        if f.name in _RUNTIME_ONLY_BUNDLE_FIELDS:
            continue
        if f.name not in data:
            continue
        value = data[f.name]
        # Skip None values for fields with non-None defaults (list fields)
        if value is None and f.default_factory is not dataclasses.MISSING:  # type: ignore[comparison-overlap]
            continue
        # Deserialize ISO datetime strings for datetime fields
        if f.name in _DATETIME_FIELDS and isinstance(value, str):
            value = datetime.fromisoformat(value)
        elif f.name in _DATETIME_LIST_FIELDS and isinstance(value, list):
            value = [
                datetime.fromisoformat(v) if isinstance(v, str) else v for v in value
            ]
        elif f.name == "imported_source_owner":
            value = imported_source_owner_from_mapping(value)
        elif f.name == "linked_repos":
            from sase.ace.tui.models._loaders._meta_enrichment_identity import (
                parse_linked_repos,
            )

            value = parse_linked_repos(value)
        elif f.name == "finalizer_status" and value is not None:
            from sase.core.agent_scan_wire_markers import (
                finalizer_status_from_mapping,
            )

            value = finalizer_status_from_mapping(value)
        elif f.name == "runner_capacity_blockers" and isinstance(value, list):
            value = tuple(item for item in value if isinstance(item, dict))
        elif f.name == "created_epic_ids" and isinstance(value, list):
            value = tuple(item for item in value if isinstance(item, str))
        elif f.name == "wait_epic_follows":
            # Imported lazily to keep sase.core.wait_epic_follow_view out of
            # the TUI startup import closure
            # (tests/ace/tui/test_app_import_budget.py).
            from sase.core.wait_epic_follow_view import epic_follow_views

            value = list(epic_follow_views(value))
        elif f.name == "wait_turn_bindings":
            from sase.core.agent_scan_wire_markers_wait_turn import (
                wait_turn_bindings_from_value,
            )

            value = wait_turn_bindings_from_value(value)
        elif f.name == "wait_identity_targets":
            from sase.core.agent_scan_wire_markers_wait_identity import (
                wait_identity_targets_from_value,
            )

            value = wait_identity_targets_from_value(value)
        elif f.name == "bare_wait":
            from sase.core.agent_scan_wire_markers_wait_identity import (
                bare_wait_from_value,
            )

            value = bare_wait_from_value(value)
        elif f.name == "feedback_plan_paths" and isinstance(value, dict):
            parsed_paths: dict[datetime, str] = {}
            for k, v in value.items():
                if not isinstance(v, str):
                    continue
                if isinstance(k, datetime):
                    parsed_paths[k] = v
                    continue
                if isinstance(k, str):
                    try:
                        parsed_paths[datetime.fromisoformat(k)] = v
                    except ValueError:
                        continue
            value = parsed_paths
        kwargs[f.name] = value

    agent = Agent(**kwargs)
    if synthesize_missing_name:
        _synthesize_dismissed_name(agent)
    return agent


def _synthesize_dismissed_name(agent: Agent) -> None:
    """Repair old dismissed bundles missing ``agent_name``.

    Older bundles were saved before dismissed bundles consistently stored
    ``agent_name``. Loading should produce a stable prefixed fallback only
    when the bundle has no stored name. Once a bundle has ``agent_name``,
    that stored name is permanent and must be preserved exactly.
    """
    from sase.agent.names import (
        add_dismissed_prefix,
    )

    if agent.agent_name:
        return

    # Only synthesize for top-level agents — workflow children inherit
    # the parent's prefixed identity through ``parent_timestamp`` and
    # were not expected to carry an ``agent_name`` in older bundles.
    if agent.is_workflow_child:
        return

    completion = agent.stop_time or agent.start_time
    if completion is None and agent.raw_suffix:
        try:
            completion = datetime.strptime(agent.raw_suffix[:14], "%Y%m%d%H%M%S")
        except ValueError:
            completion = None
    if completion is None:
        return

    base = None
    if agent.cl_name and agent.cl_name != "unknown":
        base = agent.cl_name
    elif agent.raw_suffix:
        base = agent.raw_suffix
    if not base:
        return

    agent.agent_name = add_dismissed_prefix(base, completion)
