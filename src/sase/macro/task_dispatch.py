"""Optional task_dispatch metadata for macros and workflows.

A thin adapter over the sase-core ``validate_task_dispatch`` binding. Shared
parsing and validation live in Rust; this module keeps the public
``TaskDispatch`` dataclass and maps ``InputArg`` values to ``MacroInputHint``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sase.core.rust import require_rust_binding
from sase.macro._input_hint_wire import macro_input_hint_to_wire
from sase.macro.models import UNSET, InputArg, MacroValidationError


@dataclass(frozen=True)
class TaskDispatch:
    """Validated task_dispatch declaration."""

    prompt_input: str
    bead_input: str
    delivery_kind: str = "research"
    output_stores: tuple[str, ...] = ()
    plan_arg: str = ""
    linker_args: tuple[str, ...] = ()

    def to_mapping(self) -> dict[str, Any]:
        """Return the canonical YAML mapping for this declaration."""
        return {
            "prompt_input": self.prompt_input,
            "bead_input": self.bead_input,
            "delivery_kind": self.delivery_kind,
            "output_stores": list(self.output_stores),
            "plan_arg": self.plan_arg,
            "linker_args": list(self.linker_args),
        }


def _default_display(default: object) -> str | None:
    """Serialize an input default the way core ``MacroInputHint`` expects.

    Boolean and numeric defaults stay visible. ``None``/``UNSET`` stay absent
    so optional ``default: null`` inputs remain optional.
    """
    if default is UNSET or default is None:
        return None
    if isinstance(default, str):
        return default or None
    if isinstance(default, bool):
        return "true" if default else "false"
    if isinstance(default, (int, float)):
        return str(default)
    return None


def _input_hints(inputs: list[InputArg]) -> list[dict[str, Any]]:
    hints: list[dict[str, Any]] = []
    for inp in inputs:
        if inp.is_step_input:
            continue
        hints.append(
            macro_input_hint_to_wire(
                name=inp.name,
                type=inp.type.value,
                description=inp.description,
                required=inp.default is UNSET,
                default_display=_default_display(inp.default),
                position=len(hints),
                repeatable=inp.repeatable,
                keyword_only=inp.keyword_only,
                choices=inp.choices,
                named_type=inp.named_type,
                value_role=inp.value_role,
            )
        )
    return hints


def _dispatch_from_wire(payload: Mapping[str, Any]) -> TaskDispatch:
    return TaskDispatch(
        prompt_input=str(payload["prompt_input"]),
        bead_input=str(payload["bead_input"]),
        delivery_kind=str(payload.get("delivery_kind", "research")),
        output_stores=tuple(str(item) for item in payload.get("output_stores", ())),
        plan_arg=str(payload["plan_arg"]),
        linker_args=tuple(str(item) for item in payload.get("linker_args", ())),
    )


def _validation_error(message: str, source_path: str | None) -> MacroValidationError:
    if source_path:
        return MacroValidationError(f"{source_path}: {message}")
    return MacroValidationError(message)


def task_dispatch_from_mapping(
    mapping: dict[str, Any] | None,
    inputs: list[InputArg],
    *,
    source_path: str | None = None,
) -> TaskDispatch | None:
    """Extract ``task_dispatch`` from a frontmatter/config mapping.

    Returns ``None`` when the field is absent so callers preserve existing
    task and research paths. Raises :class:`MacroValidationError` with the
    source path and the core message on malformed metadata instead of
    silently downgrading it.
    """
    if not mapping:
        return None
    validate = require_rust_binding("validate_task_dispatch")
    try:
        payload = validate(
            {
                "task_dispatch": mapping.get("task_dispatch"),
                "inputs": _input_hints(inputs),
            }
        )
    except ValueError as exc:
        raise _validation_error(str(exc), source_path) from None
    if payload is None:
        return None
    return _dispatch_from_wire(payload)


__all__ = [
    "TaskDispatch",
    "task_dispatch_from_mapping",
]
