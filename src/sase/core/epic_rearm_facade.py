"""Python facade for the sase-core epic re-arm reducer.

A reboot kills every epic waiter of the old boot. Callers collect each open
epic's slot facts in Python and pass them through :func:`evaluate_epic_rearm`.
The Rust binding owns the eligibility contract: whether an epic is re-armed
with one ``sase bead work <epic> --yes-to-all``, whether a live owner is only
told, or why the epic is skipped.

Frozen dataclasses mirror the report and verdict wires. Reason names are a
stable vocabulary: callers print them as report counts.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from sase.core.rust import optional_rust_binding

EPIC_REARM_WIRE_SCHEMA_VERSION = 1

EPIC_REARM_ACTION_REARM = "rearm"
EPIC_REARM_ACTION_NOTIFY_LIVE_OWNER = "notify_live_owner"
EPIC_REARM_ACTION_SKIP = "skip"
_ACTIONS = frozenset(
    {
        EPIC_REARM_ACTION_REARM,
        EPIC_REARM_ACTION_NOTIFY_LIVE_OWNER,
        EPIC_REARM_ACTION_SKIP,
    }
)

_EVALUATE_BINDING = "epic_rearm_evaluate"


@dataclass(frozen=True, slots=True)
class EpicRearmCrashedSlot:
    """A past-cutoff waiter that died in the current boot."""

    name: str
    artifact_dir: str


@dataclass(frozen=True, slots=True)
class EpicRearmVerdict:
    """One epic's re-arm verdict."""

    project_id: str
    epic_id: str
    action: str = EPIC_REARM_ACTION_SKIP
    reason: str = ""
    rearm_slots: tuple[str, ...] = ()
    crashed_slots: tuple[EpicRearmCrashedSlot, ...] = ()
    live_slots: tuple[str, ...] = ()
    land_agent: str | None = None
    slot_skips: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class EpicRearmReport:
    """Reducer output: verdicts sorted by project, then epic.

    ``counts`` holds ``epic_<reason>`` (one per verdict) and ``slot_<reason>``
    (every classified slot) for every reason, even at zero.
    """

    schema_version: int = EPIC_REARM_WIRE_SCHEMA_VERSION
    verdicts: tuple[EpicRearmVerdict, ...] = ()
    counts: Mapping[str, int] = field(default_factory=dict)


def _malformed(what: str) -> RuntimeError:
    return RuntimeError(f"sase_core_rs epic_rearm_evaluate returned {what}")


def _str(raw: Mapping[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str):
        raise _malformed(f"a non-string {key}")
    return value


def _optional_str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value
    return None


def _str_tuple(raw: Mapping[str, Any], key: str) -> tuple[str, ...]:
    value = raw.get(key, ())
    if not isinstance(value, Sequence) or isinstance(value, (str, bytes)):
        raise _malformed(f"a non-list {key}")
    if not all(isinstance(item, str) for item in value):
        raise _malformed(f"a non-string entry in {key}")
    return tuple(value)


def _count_map(value: object, key: str) -> dict[str, int]:
    if not isinstance(value, Mapping):
        raise _malformed(f"a non-mapping {key}")
    counts: dict[str, int] = {}
    for name, count in value.items():
        if (
            not isinstance(name, str)
            or isinstance(count, bool)
            or not isinstance(count, int)
        ):
            raise _malformed(f"a malformed {key} entry")
        counts[name] = count
    return counts


def _crashed_slot_from_wire(raw: object) -> EpicRearmCrashedSlot:
    if not isinstance(raw, Mapping):
        raise _malformed("a non-mapping crashed slot")
    return EpicRearmCrashedSlot(
        name=_str(raw, "name"), artifact_dir=_str(raw, "artifact_dir")
    )


def _verdict_from_wire(raw: object) -> EpicRearmVerdict:
    if not isinstance(raw, Mapping):
        raise _malformed("a non-mapping verdict")
    action = _str(raw, "action")
    if action not in _ACTIONS:
        raise _malformed(f"an unknown action {action!r}")
    crashed_raw = raw.get("crashed_slots", ())
    if not isinstance(crashed_raw, Sequence) or isinstance(crashed_raw, (str, bytes)):
        raise _malformed("a non-list crashed_slots")
    return EpicRearmVerdict(
        project_id=_str(raw, "project_id"),
        epic_id=_str(raw, "epic_id"),
        action=action,
        reason=_str(raw, "reason"),
        rearm_slots=_str_tuple(raw, "rearm_slots"),
        crashed_slots=tuple(_crashed_slot_from_wire(item) for item in crashed_raw),
        live_slots=_str_tuple(raw, "live_slots"),
        land_agent=_optional_str(raw.get("land_agent")),
        slot_skips=_count_map(raw.get("slot_skips", {}), "slot_skips"),
    )


def evaluate_epic_rearm(payload: Mapping[str, Any]) -> EpicRearmReport:
    """Classify each epic in *payload* through the Rust re-arm reducer.

    *payload* is the reducer input mapping (``schema_version``,
    ``current_boot_id``, ``cutoff``, ``guard``, ``epics``). Missing keys use
    the wire defaults. Raises :class:`ValueError` when the binding rejects the
    request, and :class:`RuntimeError` when the installed core predates the
    re-arm contract or returns a malformed report.
    """
    binding = optional_rust_binding(_EVALUATE_BINDING)
    if binding is None:
        raise RuntimeError(
            "sase_core_rs does not expose epic_rearm_evaluate; the installed "
            "wheel predates the epic re-arm contract"
        )
    raw = binding(dict(payload))
    if not isinstance(raw, Mapping):
        raise _malformed("a non-mapping report")
    version = raw.get("schema_version")
    if isinstance(version, bool) or not isinstance(version, int):
        raise _malformed("an invalid schema_version")
    verdicts_raw = raw.get("verdicts")
    if not isinstance(verdicts_raw, Sequence) or isinstance(verdicts_raw, (str, bytes)):
        raise _malformed("non-list verdicts")
    return EpicRearmReport(
        schema_version=version,
        verdicts=tuple(_verdict_from_wire(item) for item in verdicts_raw),
        counts=_count_map(raw.get("counts"), "counts"),
    )


__all__ = [
    "EPIC_REARM_ACTION_NOTIFY_LIVE_OWNER",
    "EPIC_REARM_ACTION_REARM",
    "EPIC_REARM_ACTION_SKIP",
    "EPIC_REARM_WIRE_SCHEMA_VERSION",
    "EpicRearmCrashedSlot",
    "EpicRearmReport",
    "EpicRearmVerdict",
    "evaluate_epic_rearm",
]
