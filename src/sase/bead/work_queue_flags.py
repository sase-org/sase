"""The queue flags of ``sase bead work``: ``-c``, ``-W``, ``-q`` and ``-u``.

Every saved launch command and every printed resume command gets its flags from
:func:`epic_queue_flags`, and recovery reads them back with
:func:`saved_epic_queue`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sase.core.runner_slots import WORKER_ROLE
from sase.core.runner_slots.queue_roles import (
    QueueRoles,
    launchable_queue_roles,
    merge_queue_roles,
    queue_role_specs,
)
from sase.core.runner_slots.urgency import launchable_urgency, urgency_level_views
from sase.macro.queue_directive import (
    QueueCapacity,
    QueueCapacityMultiplier,
    collect_queue_fields,
    validate_queue_capacity_or_multiplier,
    validate_queue_weight,
)

_CAPACITY_FLAGS = ("-c", "--capacity")
_WEIGHT_FLAGS = ("-W", "--weight")
_QUEUE_FLAGS = ("-q", "--queue")
_URGENCY_FLAGS = ("-u", "--urgency")


@dataclass(frozen=True)
class EpicQueueSettings:
    """What one epic launch says about the queue."""

    capacity: QueueCapacity | None = None
    weight: float | None = None
    queue_roles: QueueRoles = field(default_factory=dict)
    urgency: int | None = None


def parse_queue_role_specs(specs: Sequence[str]) -> dict[str, dict[str, Any]]:
    """Return the fields by role that ``--queue`` values such as ``6, role=worker`` set.

    Raises:
        ValueError: A value is not the inside of one ``%queue(..., role=...)``, or
            two of them set the same value for the same role.
    """
    occurrences: list[dict[str, Any]] = []
    for spec in specs:
        occurrence = _queue_occurrence(spec)
        if not _collected_roles([occurrence]):
            raise ValueError(
                f"--queue {spec!r} names no role. Add one, as in "
                "--queue '20, role=worker'. To set a value for every agent of the "
                "epic, use --capacity or --weight."
            )
        occurrences.append(occurrence)
    return _collected_roles(occurrences)


def _queue_occurrence(spec: str) -> dict[str, Any]:
    from sase.macro._directive_collect_occurrences import (
        collect_queue_directive_occurrences,
    )

    source = f"%queue({spec.strip()})"
    found = collect_queue_directive_occurrences(source)
    if len(found) != 1 or found[0]["source"] != source:
        raise ValueError(
            f"--queue {spec!r} is not valid. Give what goes inside the parentheses "
            "of %queue(...), as in --queue '0.5x, role=worker'."
        )
    return found[0]


def _collected_roles(occurrences: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    payload = collect_queue_fields(occurrences)
    for error in payload.get("errors") or ():
        raise ValueError(str(error.get("message") or "Invalid --queue value."))
    return {role: dict(fields) for role, fields in (payload.get("roles") or {}).items()}


def epic_queue_flags(
    capacity: QueueCapacity | None,
    weight: float | None,
    queue_roles: QueueRoles | None,
    urgency: int | None,
) -> list[str]:
    """Return the ``sase bead work`` flags that repeat these settings."""
    flags: list[str] = []
    if capacity is not None:
        capacity = validate_queue_capacity_or_multiplier(capacity)
        flags.extend(["--capacity", str(capacity)])
    if weight is not None:
        flags.extend(["--weight", str(validate_queue_weight(weight))])
    for spec in queue_role_specs(queue_roles or {}):
        flags.extend(["--queue", spec])
    flags.extend(urgency_flags(urgency))
    return flags


def urgency_flags(urgency: int | None) -> list[str]:
    """Return the ``sase bead work`` flag that repeats *urgency*."""
    return [] if urgency is None else ["--urgency", str(urgency)]


def saved_epic_queue(argv: Sequence[str]) -> EpicQueueSettings:
    """Read the queue flags back from a saved ``sase bead work`` command.

    Raises:
        ValueError: A flag has no value, or one that is not valid.
    """
    capacity: QueueCapacity | None = None
    weight: float | None = None
    urgency: int | None = None
    specs: list[str] = []
    arguments = iter(argv)
    for argument in arguments:
        if argument not in (
            *_CAPACITY_FLAGS,
            *_WEIGHT_FLAGS,
            *_QUEUE_FLAGS,
            *_URGENCY_FLAGS,
        ):
            continue
        value = next(arguments, None)
        if value is None:
            raise ValueError(f"{argument} has no value")
        if argument in _CAPACITY_FLAGS:
            capacity = validate_queue_capacity_or_multiplier(value)
        elif argument in _WEIGHT_FLAGS:
            weight = validate_queue_weight(value)
        elif argument in _URGENCY_FLAGS:
            urgency = int(value)
        else:
            specs.append(value)
    return EpicQueueSettings(capacity, weight, parse_queue_role_specs(specs), urgency)


def epic_prompt_queue_roles(
    capacity: QueueCapacity | None,
    weight: float | None,
    queue_roles: QueueRoles | None,
) -> dict[str, dict[str, Any]]:
    """Return the role lines that every prompt of an epic gets.

    A capacity or weight typed for the epic also holds for the workers that start
    inside it, so it replaces that one value of the ``worker`` line.
    """
    typed: dict[str, Any] = {}
    if isinstance(capacity, QueueCapacityMultiplier):
        typed["queue_capacity_multiplier"] = capacity.value
    elif capacity is not None:
        typed["queue_capacity"] = capacity
    if weight is not None:
        typed["weight"] = weight
    return merge_queue_roles(queue_roles, {WORKER_ROLE: typed} if typed else None)


def planner_queue_settings(
    artifacts_dir: str | Path | None, project: str | None = None
) -> EpicQueueSettings:
    """Return the role lines and the level that an agent hands to its epic.

    Its plain ``%queue`` was for that one agent, so it stays behind.
    """
    if artifacts_dir is None:
        return EpicQueueSettings()
    from sase.axe.agent_meta import read_live_agent_meta
    from sase.turns.settlement import project_name_from_artifacts_dir

    meta = read_live_agent_meta(Path(artifacts_dir).expanduser())
    return EpicQueueSettings(
        queue_roles=launchable_queue_roles(
            meta, project or project_name_from_artifacts_dir(str(artifacts_dir))
        ),
        urgency=launchable_urgency(meta),
    )


def queue_role_summaries(
    queue_roles: QueueRoles, machine_limit: int | None
) -> list[str]:
    """Render one work-plan summary line per role in *queue_roles*."""
    return [
        _queue_role_summary(role, fields, machine_limit)
        for role, fields in sorted(queue_roles.items())
    ]


def _queue_role_summary(
    role: str, fields: Mapping[str, Any], machine_limit: int | None
) -> str:
    parts: list[str] = []
    multiplier = fields.get("queue_capacity_multiplier")
    if multiplier is not None:
        from sase.macro.queue_units import multiplier_capacity_preview

        share = QueueCapacityMultiplier(float(multiplier))
        preview = multiplier_capacity_preview(share, machine_limit)
        parts.append(f"capacity {preview or f"{share} of this machine's limit"}")
    elif (capacity := fields.get("queue_capacity")) is not None:
        parts.append(f"capacity {capacity}")
    if (priority := fields.get("priority")) is not None:
        parts.append(f"priority {priority}")
    if (weight := fields.get("weight")) is not None:
        parts.append(f"weight {weight:g}")
    return f"  Queue for role {role}: {' · '.join(parts)}"


def urgency_summaries(urgency: int | None, machine_limit: int | None) -> list[str]:
    """Render the work-plan summary line of *urgency*, if there is one."""
    return [
        f"  Urgency: {view}"
        for view in urgency_level_views(machine_limit)
        if view.level == urgency
    ]


__all__ = [
    "EpicQueueSettings",
    "epic_prompt_queue_roles",
    "epic_queue_flags",
    "parse_queue_role_specs",
    "planner_queue_settings",
    "queue_role_summaries",
    "saved_epic_queue",
    "urgency_flags",
    "urgency_summaries",
]
