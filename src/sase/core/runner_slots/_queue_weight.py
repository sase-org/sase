"""Shared queue-weight validation, role weights, and turn-weight resolution.

Explicit ``0.0`` is a valid non-occupying weight. Implicit zero stays
invalid, matching the Rust record/marker/fleet helpers. The precedence between
an override, the prompt, a role weight, and the turn before is one Rust rule
that :func:`resolve_turn_queue_weight` wraps.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

QUEUE_WEIGHT_ERROR = (
    "queue_weight must be a non-negative finite number; "
    "0 is valid only when queue_weight_explicit is true"
)
MONITOR_QUEUE_WEIGHT_OVERRIDDEN_KEY = "monitor_queue_weight_overridden"
MONITOR_INHERITED_QUEUE_WEIGHT_KEY = "monitor_inherited_queue_weight"
MONITOR_INHERITED_QUEUE_WEIGHT_EXPLICIT_KEY = "monitor_inherited_queue_weight_explicit"

WORKER_ROLE = "worker"
PLANNER_ROLE = "planner"
BUILT_IN_ROLES = ("default", PLANNER_ROLE, "researcher", WORKER_ROLE)
AGENT_ROLE_KEY = "agent_role"


def agent_role_name(value: object) -> str | None:
    """Accept built-in and custom role names."""
    return (
        value
        if isinstance(value, str) and re.fullmatch("[a-z][a-z0-9_]*", value)
        else None
    )


def recorded_agent_role(meta: Mapping[str, Any]) -> str | None:
    """Translate old live records without reserving their names as new roles."""
    role = agent_role_name(meta.get(AGENT_ROLE_KEY))
    if role is None and meta.get("queue_weight_role") in (
        "coder",
        "epic_phase",
        "epic_land",
    ):
        return WORKER_ROLE
    return role


def valid_queue_weight(value: object, *, explicit: bool) -> float | None:
    """Return a finite queue weight, accepting ``0.0`` only when *explicit*."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    weight = float(value)
    if not math.isfinite(weight):
        return None
    if weight == 0.0:
        return 0.0 if explicit else None
    if weight < 0.0:
        return None
    return weight


def inheritable_queue_weight(meta: Mapping[str, Any]) -> tuple[float | None, bool]:
    """Return the weight and explicitness a successor should inherit.

    User-authored explicit ``0.0`` stays ``(0.0, True)``. A positive weight
    is inherited implicitly so lineage claim reuse still works. A host
    ``queue_weight_override`` (the epic-launch monitor's quiet zero) is not
    inherited: successors receive the pre-override values, or ``(None, False)``
    when the starter had no weight. A role granted to the turn ends with it, so
    a successor gets the weight from before the grant.
    """
    from .role_grant import without_role_grant

    meta = without_role_grant(meta)
    if meta.get(MONITOR_QUEUE_WEIGHT_OVERRIDDEN_KEY) is True:
        if MONITOR_INHERITED_QUEUE_WEIGHT_KEY not in meta:
            return None, False
        return _inheritable_from_stored(
            meta.get(MONITOR_INHERITED_QUEUE_WEIGHT_KEY),
            meta.get(MONITOR_INHERITED_QUEUE_WEIGHT_EXPLICIT_KEY) is True,
        )
    if meta.get("queue_weight_invalid") is True:
        return None, False
    if "queue_weight" not in meta:
        return None, False
    return _inheritable_from_stored(
        meta.get("queue_weight"),
        meta.get("queue_weight_explicit") is True,
    )


def _inheritable_from_stored(
    value: object, explicit: bool
) -> tuple[float | None, bool]:
    weight = valid_queue_weight(value, explicit=explicit)
    if weight is None:
        return None, False
    if weight == 0.0:
        return 0.0, True
    return weight, False


def project_role_config_path(project: str | None) -> Path | None:
    """Return the config file in *project*'s primary checkout, if it has one."""
    from sase.bead.workspace import resolve_primary_workspace_for_project
    from sase.content_layout import resolve_project_config_read_path
    from sase.project_aliases import resolve_project_alias_ref

    primary = None
    if project:
        primary = resolve_primary_workspace_for_project(
            resolve_project_alias_ref(project)
        )
    return resolve_project_config_read_path(primary) if primary else None


def _role_config(project: str | None) -> object:
    """Read the target project's settings even in a multi-project host."""
    from sase.config.core import config_source_identity, stat_token

    local = project_role_config_path(project)
    local_token = stat_token(local) if local else None
    return _roles_for_sources(local, config_source_identity(), local_token)


@lru_cache(maxsize=32)
def _roles_for_sources(
    local: Path | None, _sources: tuple[Any, ...], _local_token: tuple[Any, ...] | None
) -> object:
    """Re-merge only when a poll observes a change to a config source."""
    from sase.config.core import load_merged_config_for_local_path

    return load_merged_config_for_local_path(local).get("roles", {})


def project_roles(project: str | None) -> dict[str, dict[str, Any]]:
    """Validate the merged settings without materializing inherited fields."""
    from sase.macro.queue_directive import (
        queue_capacity_json_fields,
        validate_queue_capacity_or_multiplier,
    )

    roles: dict[str, dict[str, Any]] = {name: {} for name in BUILT_IN_ROLES}
    try:
        configured = _role_config(project)
    except (OSError, ValueError) as exc:
        log.warning("Cannot load roles for %s: %s", project, exc)
        return roles
    if not isinstance(configured, dict):
        log.warning("Ignoring invalid roles mapping: %r", configured)
        return roles
    for name, settings in configured.items():
        if agent_role_name(name) is None or not isinstance(settings, dict):
            log.warning("Ignoring invalid roles.%s: %r", name, settings)
            continue
        role = roles.setdefault(name, {})
        for key, value in settings.items():
            if value is None:
                continue
            if key == "weight":
                weight = valid_queue_weight(value, explicit=False)
                if weight is not None:
                    role[key] = weight
                    continue
            elif key == "description" and isinstance(value, str):
                role[key] = value
                continue
            elif key == "capacity":
                try:
                    budget = validate_queue_capacity_or_multiplier(value)
                except ValueError:
                    pass
                else:
                    role.update(queue_capacity_json_fields(budget))
                    continue
            log.warning("Ignoring invalid roles.%s.%s: %r", name, key, value)
    return roles


@dataclass(frozen=True)
class TurnQueueWeight:
    """A turn's claim decision and its role's current capacity default."""

    weight: float
    explicit: bool
    source: str
    role: str
    starts_role: bool
    acquires_claim: bool
    capacity: int | None
    capacity_multiplier: float | None
    description: str | None


def resolve_turn_queue_weight(
    *,
    predecessor: Mapping[str, Any] | None,
    turn_role: str | None,
    project: str | None = None,
    prompt_weight: float | None = None,
    panel_weight: float | None = None,
    same_process: bool = False,
) -> TurnQueueWeight:
    """Ask core to choose the role, weight and claim for this turn."""
    from sase.core.rust import require_rust_binding
    from sase.plan_chain import agent_session_role_value

    from .role_grant import without_role_grant

    request: dict[str, Any] = {
        "panel_weight": panel_weight,
        "prompt_weight": prompt_weight,
        "turn_role": turn_role,
        "roles": project_roles(project),
        "same_process": same_process,
    }
    if predecessor is not None:
        predecessor = without_role_grant(predecessor)
        weight, explicit = inheritable_queue_weight(predecessor)
        previous_role = recorded_agent_role(predecessor)
        if previous_role is None and agent_session_role_value(predecessor) == "code":
            previous_role = WORKER_ROLE
        request["predecessor"] = {
            "weight": weight,
            "weight_explicit": explicit
            or predecessor.get("queue_weight_explicit") is True,
            "agent_role": previous_role,
        }
    resolved = require_rust_binding("resolve_turn_queue_weight")(request)
    return TurnQueueWeight(
        weight=float(resolved["weight"]),
        explicit=resolved["explicit"] is True,
        source=str(resolved["source"]),
        role=resolved["agent_role"],
        starts_role=resolved["starts_role"] is True,
        acquires_claim=resolved["claim_action"] == "acquire",
        capacity=resolved.get("capacity"),
        capacity_multiplier=resolved.get("capacity_multiplier"),
        description=resolved.get("description"),
    )
