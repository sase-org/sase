"""Thin Python adapter for the shared Rust `%queue` / `%q` contract."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib import import_module
from typing import Any

from sase.core.rust import require_rust_binding


@dataclass(frozen=True)
class QueueCapacityMultiplier:
    """A capacity budget of ``value`` times the live machine limit.

    ``str()`` gives the canonical ``<M>x`` spelling. Admission works the units
    out again on every poll, so the value is never resolved to an integer here.
    """

    value: float

    def __post_init__(self) -> None:
        if format_queue_capacity_multiplier(self.value) is None:
            raise ValueError(
                f"Invalid %queue(capacity=...) multiplier value: {self.value!r}."
            )

    def __str__(self) -> str:
        return str(format_queue_capacity_multiplier(self.value))


type QueueCapacity = int | QueueCapacityMultiplier


def collect_queue_fields(
    occurrences: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Validate and merge queue occurrences through the Rust contract."""
    flags = launch_feature_flag_keys()
    payload = _collect_queue_fields_raw(occurrences, flags)
    if _has_legacy_capacity_keyword_error(payload):
        payload = _collect_queue_fields_raw(
            _legacy_capacity_occurrences(occurrences),
            flags,
        )
    return _normalize_queue_payload(payload)


def _collect_queue_fields_raw(
    occurrences: Sequence[Mapping[str, Any]],
    enabled_feature_flags: Sequence[str],
) -> dict[str, Any]:
    binding = require_rust_binding("collect_queue_fields")
    try:
        payload = binding(list(occurrences), list(enabled_feature_flags))
    except TypeError:
        payload = binding(list(occurrences))
    if not isinstance(payload, dict):
        return {"fields": None, "errors": []}
    return dict(payload)


def _has_legacy_capacity_keyword_error(payload: Mapping[str, Any]) -> bool:
    errors = payload.get("errors")
    if not isinstance(errors, list):
        return False
    return any(
        isinstance(error, Mapping)
        and error.get("code") == "unknown-queue-keyword"
        and "capacity" in str(error.get("message") or "")
        for error in errors
    )


def _legacy_capacity_occurrences(
    occurrences: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """Translate public capacity args for older Rust wheels that named runners."""
    translated: list[dict[str, Any]] = []
    for occurrence in occurrences:
        item = dict(occurrence)
        args: list[Any] = []
        for arg in item.get("args") or []:
            if isinstance(arg, Mapping):
                arg_item = dict(arg)
                if arg_item.get("name") == "capacity":
                    arg_item["name"] = "runners"
                args.append(arg_item)
            else:
                args.append(arg)
        item["args"] = args
        translated.append(item)
    return translated


def _normalize_queue_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    normalized = dict(payload)
    fields = normalized.get("fields")
    if isinstance(fields, Mapping):
        field_items = dict(fields)
        if "capacity" not in field_items and "queue_capacity" in field_items:
            field_items["capacity"] = field_items.pop("queue_capacity")
        if "capacity" not in field_items and "runners" in field_items:
            field_items["capacity"] = field_items.pop("runners")
        normalized["fields"] = field_items
    errors = normalized.get("errors")
    if isinstance(errors, list):
        normalized["errors"] = [_normalize_queue_error(error) for error in errors]
    return normalized


def _normalize_queue_error(error: Any) -> Any:
    if not isinstance(error, Mapping):
        return error
    item = dict(error)
    message = item.get("message")
    if isinstance(message, str):
        item["message"] = (
            message.replace("%queue runners", "%queue capacity")
            .replace("%queue queue_capacity", "%queue capacity")
            .replace("runners=", "capacity=")
            .replace("queue_capacity=", "capacity=")
        )
    return item


def format_queue_directive(
    *,
    capacity: QueueCapacity | None = None,
    capacity_multiplier: float | None = None,
    priority: int | None = None,
    weight: float | None = None,
) -> str | None:
    """Return canonical `%queue(...)`, omitting absent fields."""
    if isinstance(capacity, QueueCapacityMultiplier):
        if capacity_multiplier is not None:
            raise ValueError("Give a capacity multiplier once, not twice.")
        capacity_multiplier = capacity.value
        capacity = None
    payload: dict[str, int | float] = {}
    if capacity is not None:
        payload["capacity"] = capacity
    if capacity_multiplier is not None:
        payload["queue_capacity_multiplier"] = capacity_multiplier
    if priority is not None:
        payload["priority"] = priority
    if weight is not None:
        payload["weight"] = weight
    format_binding = require_rust_binding("format_queue_directive")
    try:
        formatted = format_binding(payload)
    except ValueError as exc:
        if "unknown field `capacity`" not in str(exc):
            raise
        legacy_payload = dict(payload)
        if "capacity" in legacy_payload:
            legacy_payload["queue_capacity"] = legacy_payload.pop("capacity")
        try:
            formatted = format_binding(legacy_payload)
        except ValueError as legacy_exc:
            if "unknown field `queue_capacity`" not in str(legacy_exc):
                raise
            if "queue_capacity" in legacy_payload:
                legacy_payload["runners"] = legacy_payload.pop("queue_capacity")
            formatted = format_binding(legacy_payload)
        if not formatted:
            return None
        return (
            str(formatted)
            .replace("queue_capacity=", "capacity=")
            .replace("runners=", "capacity=")
        )
    return str(formatted) if formatted else None


def parse_queue_capacity_value(value: object) -> dict[str, Any]:
    """Parse an integer capacity or ``<M>x`` multiplier through Rust."""
    binding = require_rust_binding("parse_queue_capacity_value")
    raw = str(value).strip()
    try:
        parsed = binding(raw, launch_feature_flag_keys())
    except TypeError:
        parsed = binding(raw)
    return dict(parsed) if isinstance(parsed, Mapping) else {}


def format_queue_capacity_multiplier(value: object) -> str | None:
    """Format a persisted multiplier canonically (for example ``1.5x``)."""
    if isinstance(value, bool):
        return None
    try:
        numeric = float(str(value))
    except (TypeError, ValueError):
        return None
    formatted = require_rust_binding("format_queue_capacity_multiplier")(numeric)
    return str(formatted) if formatted else None


def validate_queue_capacity(value: object) -> int:
    """Validate a capacity budget through the Rust queue contract.

    Rejects booleans and invalid numeric input without coercing them to a
    valid budget. Callers treat omission separately; ``None`` is not a
    capacity value.
    """
    if isinstance(value, bool) or value is None:
        raise ValueError(
            "%queue(capacity=...) requires a positive integer; "
            "boolean values are rejected."
        )
    if isinstance(value, int):
        if value < 0:
            raise ValueError("%queue(capacity=...) requires a positive integer.")
        raw = str(value)
    elif isinstance(value, str):
        raw = value.strip()
        if not raw:
            raise ValueError("%queue(capacity=...) requires a positive integer.")
    else:
        raise ValueError(
            "%queue(capacity=...) requires a positive integer; "
            "fractional, boolean, and nonnumeric values are rejected."
        )
    fields = _validated_queue_fields(f"%q:{raw}", {"value": raw})
    capacity = fields.get(
        "capacity",
        fields.get("queue_capacity", fields.get("runners")),
    )
    if capacity is None:
        raise ValueError("%queue(capacity=...) requires a positive integer.")
    return int(capacity)


def validate_queue_capacity_or_multiplier(value: object) -> QueueCapacity:
    """Validate a capacity given as units (``3``) or a multiplier (``0.6x``).

    An already validated multiplier comes back unchanged, because launch code
    validates the same value more than once.
    """
    if isinstance(value, QueueCapacityMultiplier):
        return value
    if isinstance(value, str):
        parsed = parse_queue_capacity_value(value)
        multiplier = parsed.get("queue_capacity_multiplier")
        if multiplier is not None:
            return QueueCapacityMultiplier(float(multiplier))
    return validate_queue_capacity(value)


def queue_capacity_json_fields(
    capacity: QueueCapacity | None,
) -> dict[str, int | float]:
    """Return the JSON fields that report *capacity*, or none when omitted."""
    if capacity is None:
        return {}
    if isinstance(capacity, QueueCapacityMultiplier):
        return {"capacity_multiplier": capacity.value}
    return {"capacity": capacity}


def queue_multiplier_units(
    multiplier: float, effective_limit: float | None
) -> float | None:
    """Return the units *multiplier* comes to at *effective_limit*.

    ``None`` for an invalid multiplier, or for a limit that is missing, not
    finite or not above zero.
    """
    if (
        effective_limit is None
        or not math.isfinite(effective_limit)
        or effective_limit <= 0
    ):
        return None
    units = require_rust_binding("resolve_queue_capacity_multiplier")(
        multiplier, float(effective_limit)
    )
    return float(units) if units is not None else None


def validate_queue_weight(value: object) -> float:
    """Validate an explicit load, including zero, with the Rust queue parser."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("%queue(weight=...) requires a non-negative finite number.")
    raw = str(value).strip()
    fields = _validated_queue_fields(
        f"%q(weight={raw})", {"name": "weight", "value": raw}
    )
    return float(fields["weight"])


def _validated_queue_fields(source: str, arg: dict[str, str]) -> Mapping[str, Any]:
    payload = collect_queue_fields(
        [
            {
                "source": source,
                "source_span": [0, len(source)],
                "args": [arg],
                "has_plus_suffix": False,
            }
        ]
    )
    errors = payload.get("errors")
    if isinstance(errors, list) and errors:
        first = errors[0]
        if isinstance(first, Mapping):
            message = str(first.get("message") or "Invalid %queue directive.")
        else:
            message = "Invalid %queue directive."
        raise ValueError(message)
    fields = payload.get("fields")
    if not isinstance(fields, Mapping):
        raise ValueError("Invalid %queue directive.")
    return fields


def raise_capacity_to_weight(capacity: int, weight: float) -> int:
    """Return the integer budget to author for a launch of *weight*.

    Admission lifts any smaller budget to exactly the weight. An integer weight
    can say so in the prompt. Rounding a fractional one up would let the launch
    start beside load that it has to wait for.
    """
    if weight > capacity and float(weight).is_integer():
        return int(weight)
    return capacity


def queue_admission_limit(
    *,
    capacity: int | None,
    explicit: bool,
    multiplier: float | None,
    weight: float,
    effective_limit: float | None,
) -> float | None:
    """Return the budget that admission uses for an authored one, in units.

    ``None`` when the budget scales with a machine limit that is not known.
    """
    if effective_limit is None:
        if capacity is None:
            return None
        # An integer budget does not depend on the machine limit.
        effective_limit = 1.0
    payload = require_rust_binding("normalize_persisted_queue_capacity")(
        capacity,
        explicit,
        weight,
        effective_limit,
        True,
        queue_capacity_multiplier=multiplier,
    )
    limit = payload.get("admission_limit") if isinstance(payload, Mapping) else None
    return float(limit) if isinstance(limit, (int, float)) else None


def resolve_authored_queue_capacity(
    data: Mapping[str, Any],
) -> tuple[int | None, bool]:
    """Return canonical capacity and explicitness from mixed spellings.

    Canonical ``queue_capacity`` wins when both spellings are present.
    Omission, explicit false, and explicit zero stay distinguishable.
    """
    if "queue_capacity" in data:
        raw = data.get("queue_capacity")
        explicit = bool(data.get("queue_capacity_explicit"))
    elif "wait_runners" in data:
        raw = data.get("wait_runners")
        explicit = bool(data.get("wait_runners_explicit"))
    else:
        return None, bool(
            data.get("queue_capacity_explicit") or data.get("wait_runners_explicit")
        )
    if type(raw) is int and raw >= 0:
        return raw, explicit
    return None, explicit


def resolve_authored_queue_capacity_multiplier(
    data: Mapping[str, Any],
) -> float | None:
    """Return the valid multiplier unless this source carries an integer capacity.

    The persisted pair is deliberately mutually exclusive.  Integer capacity wins
    during compatibility reads when an older writer left both keys behind.
    """
    if "queue_capacity" in data or "wait_runners" in data:
        return None
    raw = data.get("queue_capacity_multiplier")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if format_queue_capacity_multiplier(value) is not None else None


def reauthor_capacity_for_prefix(
    capacity: int | None,
    *,
    explicit: bool,
    weight: float | None = None,
) -> int | None:
    """Return a capacity safe to put through the new-authored parser.

    Persisted explicit zero is an exact effective-weight drain, not a value
    the parser accepts. Implicit zero is "no authored budget" and is omitted
    rather than reauthored as ``capacity=0``.
    """
    if capacity is None or not explicit:
        return None
    effective_weight = 1.0 if weight is None else float(weight)
    try:
        binding = getattr(
            import_module("sase_core_rs"),
            "normalize_persisted_queue_capacity",
            None,
        )
    except ImportError:
        binding = None
    if callable(binding):
        payload = binding(capacity, explicit, effective_weight, 1.0, True)
        if isinstance(payload, dict) and "reauthor_capacity" in payload:
            value = payload.get("reauthor_capacity")
            return int(value) if type(value) is int else None
    if capacity == 0:
        return None
    return capacity


def reauthor_capacity_multiplier_for_prefix(
    multiplier: float | None,
    *,
    capacity: int | None = None,
    explicit: bool = False,
    weight: float | None = None,
) -> float | None:
    """Return the Rust-normalized multiplier safe to put in a continuation."""
    if capacity is not None or multiplier is None:
        return None
    effective_weight = 1.0 if weight is None else float(weight)
    try:
        binding = getattr(
            import_module("sase_core_rs"),
            "normalize_persisted_queue_capacity",
            None,
        )
    except ImportError:
        binding = None
    if callable(binding):
        payload = binding(
            None,
            explicit,
            effective_weight,
            1.0,
            True,
            queue_capacity_multiplier=multiplier,
        )
        if isinstance(payload, Mapping):
            value = payload.get("reauthor_multiplier")
            if format_queue_capacity_multiplier(value) is not None:
                return float(str(value))
    return (
        multiplier if format_queue_capacity_multiplier(multiplier) is not None else None
    )


def launch_feature_flag_keys() -> list[str]:
    """Return currently enabled launch/editor flags for Rust entry points.

    The queue capacity budget is unconditional now that its sunset flag
    retired; only the agent-holds capability still travels here.
    """
    from sase.macro.hold_directive import AGENT_HOLDS_FLAG

    return [AGENT_HOLDS_FLAG]
