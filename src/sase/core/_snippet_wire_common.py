"""Shared wire types and low-level validation helpers for snippet Rust facades."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

SNIPSTOP_WIRE_SCHEMA_VERSION = 1

_CALL_STATUSES = frozenset({"resolved", "missing", "cycle"})
SnippetCallStatus = Literal["resolved", "missing", "cycle"]


class SnippetConflictError(RuntimeError):
    """Raised when a Snipstop config file changed on disk since being read."""

    def __init__(
        self,
        path: str | object,
        expected: str = "",
        actual: str = "",
    ) -> None:
        self.path = str(path)
        self.expected = expected
        self.actual = actual
        detail = (
            f"snippet config conflict on {self.path}; reload and retry "
            f"(expected digest {expected}, found {actual})"
            if expected or actual
            else f"snippet config conflict on {self.path}; reload and retry"
        )
        super().__init__(detail)


@dataclass(frozen=True, slots=True)
class SnippetSourceSpan:
    """Byte span of one authored ``#[...]`` call in a raw template."""

    start: int
    end: int


@dataclass(frozen=True, slots=True)
class SnippetTriggerValidation:
    """Rust trigger-shape check for one explicit catalog key."""

    trigger: str
    valid: bool
    reason: str | None = None


@dataclass(frozen=True, slots=True)
class SnippetCall:
    """One syntactically valid snippet call scanned from a raw template."""

    authored_target: str
    canonical_target: str | None
    positional_args: tuple[str, ...]
    span: SnippetSourceSpan
    status: SnippetCallStatus


@dataclass(frozen=True, slots=True)
class SnippetDiagnostic:
    """Missing-target, cycle, or invalid-trigger diagnostic from Rust."""

    code: str
    message: str
    trigger: str
    target: str | None = None
    span: SnippetSourceSpan | None = None
    cycle: tuple[str, ...] | None = None


def require_str(value: Any, field: str, *, context: str) -> str:
    if not isinstance(value, str):
        raise TypeError(f"{context} field {field!r} must be a string")
    return value


def require_optional_str(value: Any, field: str, *, context: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError(f"{context} field {field!r} must be a string or null")
    return value


def require_bool(value: Any, field: str, *, context: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{context} field {field!r} must be a boolean")
    return value


def require_optional_bool(value: Any, field: str, *, context: str) -> bool | None:
    if value is None:
        return None
    if not isinstance(value, bool):
        raise TypeError(f"{context} field {field!r} must be a boolean or null")
    return value


def require_nonneg_int(value: Any, field: str, *, context: str) -> int:
    if type(value) is not int or value < 0:
        raise TypeError(f"{context} field {field!r} must be a non-negative integer")
    return value


def require_optional_nonneg_int(value: Any, field: str, *, context: str) -> int | None:
    if value is None:
        return None
    return require_nonneg_int(value, field, context=context)


def require_str_tuple(value: Any, field: str, *, context: str) -> tuple[str, ...]:
    if not isinstance(value, Sequence) or isinstance(value, str | bytes):
        raise TypeError(f"{context} field {field!r} must be a list")
    items: list[str] = []
    for entry in value:
        if not isinstance(entry, str):
            raise TypeError(f"{context} field {field!r} contains a non-string entry")
        items.append(entry)
    return tuple(items)


def require_string_mapping(value: Any, field: str, *, context: str) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{context} field {field!r} must be a mapping")
    normalized: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise TypeError(
                f"{context} field {field!r} contains non-string key {key!r}"
            )
        if not isinstance(item, str):
            raise TypeError(
                f"{context} field {field!r} contains non-string value for key {key!r}"
            )
        normalized[key] = item
    return normalized


def require_trigger_validation(
    value: Any,
    field: str,
    *,
    context: str,
    expected_trigger: str | None = None,
) -> SnippetTriggerValidation:
    if not isinstance(value, Mapping):
        raise TypeError(f"{context} field {field!r} must be a mapping")
    raw_trigger = value.get("trigger")
    if not isinstance(raw_trigger, str):
        raise TypeError(f"{context} field {field!r} trigger must be a string")
    trigger = raw_trigger
    if expected_trigger is not None and trigger != expected_trigger:
        raise ValueError(
            f"{context} field {field!r} trigger {trigger!r} "
            f"does not match key {expected_trigger!r}"
        )
    valid = value.get("valid")
    if not isinstance(valid, bool):
        raise TypeError(f"{context} field {field!r} valid must be a boolean")
    reason = value.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise TypeError(f"{context} field {field!r} reason must be a string or null")
    return SnippetTriggerValidation(trigger=trigger, valid=valid, reason=reason)


def _require_span(value: Any, field: str, *, context: str) -> SnippetSourceSpan:
    if not isinstance(value, Mapping):
        raise TypeError(f"{context} field {field!r} must be a mapping")
    start = require_nonneg_int(value.get("start"), f"{field}.start", context=context)
    end = require_nonneg_int(value.get("end"), f"{field}.end", context=context)
    if start > end:
        raise ValueError(f"{context} field {field!r} start must be <= end")
    return SnippetSourceSpan(start=start, end=end)


def require_call(value: Any, field: str, *, context: str) -> SnippetCall:
    if not isinstance(value, Mapping):
        raise TypeError(f"{context} field {field!r} must be a mapping")
    authored = value.get("authored_target")
    if not isinstance(authored, str):
        raise TypeError(f"{context} field {field!r} authored_target must be a string")
    canonical = value.get("canonical_target")
    if canonical is not None and not isinstance(canonical, str):
        raise TypeError(
            f"{context} field {field!r} canonical_target must be a string or null"
        )
    positional = value.get("positional_args")
    if not isinstance(positional, Sequence) or isinstance(positional, str | bytes):
        raise TypeError(f"{context} field {field!r} positional_args must be a list")
    args: list[str] = []
    for entry in positional:
        if not isinstance(entry, str):
            raise TypeError(
                f"{context} field {field!r} positional_args contains a non-string entry"
            )
        args.append(entry)
    status = value.get("status")
    if status not in _CALL_STATUSES:
        raise ValueError(
            f"{context} field {field!r} status must be one of resolved, missing, cycle"
        )
    typed_status: SnippetCallStatus = status  # type: ignore[assignment]
    return SnippetCall(
        authored_target=authored,
        canonical_target=canonical,
        positional_args=tuple(args),
        span=_require_span(value.get("span"), f"{field}.span", context=context),
        status=typed_status,
    )


def require_diagnostics(
    value: Any, field: str = "diagnostics", *, context: str
) -> tuple[SnippetDiagnostic, ...]:
    if not isinstance(value, Sequence) or isinstance(value, str | bytes):
        raise TypeError(f"{context} field {field!r} must be a list")
    return tuple(
        _require_diagnostic(item, f"{field}[{index}]", context=context)
        for index, item in enumerate(value)
    )


def _require_diagnostic(value: Any, field: str, *, context: str) -> SnippetDiagnostic:
    if not isinstance(value, Mapping):
        raise TypeError(f"{context} field {field!r} must be a mapping")
    code = value.get("code")
    message = value.get("message")
    trigger = value.get("trigger")
    if not isinstance(code, str):
        raise TypeError(f"{context} field {field!r} code must be a string")
    if not isinstance(message, str):
        raise TypeError(f"{context} field {field!r} message must be a string")
    if not isinstance(trigger, str):
        raise TypeError(f"{context} field {field!r} trigger must be a string")
    target = value.get("target")
    if target is not None and not isinstance(target, str):
        raise TypeError(f"{context} field {field!r} target must be a string or null")
    raw_span = value.get("span")
    span = (
        None
        if raw_span is None
        else _require_span(raw_span, f"{field}.span", context=context)
    )
    raw_cycle = value.get("cycle")
    if raw_cycle is None:
        cycle = None
    else:
        if not isinstance(raw_cycle, Sequence) or isinstance(raw_cycle, str | bytes):
            raise TypeError(f"{context} field {field!r} cycle must be a list or null")
        names: list[str] = []
        for entry in raw_cycle:
            if not isinstance(entry, str):
                raise TypeError(
                    f"{context} field {field!r} cycle contains a non-string entry"
                )
            names.append(entry)
        cycle = tuple(names)
    return SnippetDiagnostic(
        code=code,
        message=message,
        trigger=trigger,
        target=target,
        span=span,
        cycle=cycle,
    )
