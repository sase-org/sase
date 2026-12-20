"""Optional task_dispatch metadata for macros and workflows.

Mirrors the Rust ``TaskDispatchWire`` contract in sase-core
(``macro_catalog::task_dispatch``): a declaration that binds the task brief,
bead ID, delivery, stores, and planning/linker controls to declared inputs.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from .models import InputArg, InputType, MacroValidationError, UNSET

_TASK_DISPATCH_FIELDS = (
    "prompt_input",
    "bead_input",
    "delivery_kind",
    "output_stores",
    "plan_arg",
    "linker_args",
)

_VALID_STORES = ("research", "agents")


def _is_jinja_identifier(name: object) -> bool:
    if not isinstance(name, str) or not name:
        return False
    first, rest = name[0], name[1:]
    if not (first.isascii() and (first.isalpha() or first == "_")):
        return False
    return all(ch.isascii() and (ch.isalnum() or ch == "_") for ch in rest)


def _is_bool_default(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return True
    if isinstance(value, str):
        return value.strip().lower() in (
            "true",
            "false",
            "yes",
            "no",
            "on",
            "off",
            "1",
            "0",
        )
    return False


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


def parse_task_dispatch(
    raw: Any,
    inputs: list[InputArg],
    *,
    source_path: str | None = None,
) -> TaskDispatch | None:
    """Parse and validate an optional task_dispatch declaration.

    Returns ``None`` when absent so callers preserve existing task and
    research paths. Raises :class:`MacroValidationError` on malformed
    metadata instead of silently downgrading it.
    """
    del source_path
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise MacroValidationError("task_dispatch: expected a mapping")
    for key in raw:
        if key not in _TASK_DISPATCH_FIELDS:
            raise MacroValidationError(f"task_dispatch.{key}: unknown field")
    for key in _TASK_DISPATCH_FIELDS:
        if key not in raw:
            raise MacroValidationError(f"task_dispatch.{key}: missing required field")

    def scalar(key: str) -> str:
        value = raw[key]
        if not isinstance(value, str):
            raise MacroValidationError(f"task_dispatch.{key}: expected a string")
        return value

    def string_list(key: str) -> list[str]:
        value = raw[key]
        if not isinstance(value, list):
            raise MacroValidationError(
                f"task_dispatch.{key}: expected a sequence of strings"
            )
        items: list[str] = []
        for index, item in enumerate(value):
            if not isinstance(item, str):
                raise MacroValidationError(
                    f"task_dispatch.{key}[{index}]: expected a string"
                )
            items.append(item)
        return items

    prompt_input = scalar("prompt_input")
    bead_input = scalar("bead_input")
    delivery_kind = scalar("delivery_kind")
    output_stores = string_list("output_stores")
    plan_arg = scalar("plan_arg")
    linker_args = string_list("linker_args")

    dispatch = TaskDispatch(
        prompt_input=prompt_input,
        bead_input=bead_input,
        delivery_kind=delivery_kind,
        output_stores=tuple(output_stores),
        plan_arg=plan_arg,
        linker_args=tuple(linker_args),
    )
    validate_task_dispatch(dispatch, inputs)
    return dispatch


def validate_task_dispatch(dispatch: TaskDispatch, inputs: list[InputArg]) -> None:
    """Validate a parsed declaration against the effective inputs."""
    if dispatch.delivery_kind != "research":
        raise MacroValidationError("task_dispatch.delivery_kind: expected `research`")
    if not dispatch.output_stores:
        raise MacroValidationError(
            "task_dispatch.output_stores: expected at least one output store"
        )
    seen_stores: set[str] = set()
    for index, store in enumerate(dispatch.output_stores):
        if store not in _VALID_STORES:
            raise MacroValidationError(
                f"task_dispatch.output_stores[{index}]: expected `research` or `agents`"
            )
        if store in seen_stores:
            raise MacroValidationError(
                f"task_dispatch.output_stores[{index}]: duplicate store `{store}`"
            )
        seen_stores.add(store)
    if not dispatch.linker_args:
        raise MacroValidationError(
            "task_dispatch.linker_args: expected at least one linker control"
        )

    roles: list[tuple[str, int | None, str, str]] = [
        ("prompt_input", None, dispatch.prompt_input, "text"),
        ("bead_input", None, dispatch.bead_input, "word"),
        ("plan_arg", None, dispatch.plan_arg, "bool"),
    ]
    roles.extend(
        ("linker_args", index, name, "bool")
        for index, name in enumerate(dispatch.linker_args)
    )
    assigned: set[str] = set()
    by_name: dict[str, list[InputArg]] = {}
    for candidate in inputs:
        by_name.setdefault(candidate.name, []).append(candidate)
    for field_name, role_index, name, expected in roles:
        where = field_name if role_index is None else f"{field_name}[{role_index}]"
        if not _is_jinja_identifier(name):
            raise MacroValidationError(
                f"task_dispatch.{where}: expected an input identifier"
            )
        if name in assigned:
            raise MacroValidationError(
                f"task_dispatch.{where}: input `{name}` already has a dispatch role"
            )
        assigned.add(name)
        matches = by_name.get(name, [])
        if not matches:
            raise MacroValidationError(f"task_dispatch.{where}: unknown input `{name}`")
        if len(matches) > 1:
            raise MacroValidationError(
                f"task_dispatch.{where}: duplicate input `{name}`"
            )
        target = matches[0]
        if target.named_type is not None or target.repeatable:
            raise MacroValidationError(
                f"task_dispatch.{where}: input `{name}` must be a single `{expected}`"
            )
        want = {
            "text": InputType.TEXT,
            "word": InputType.WORD,
            "bool": InputType.BOOL,
        }[expected]
        if target.type is not want:
            raise MacroValidationError(
                f"task_dispatch.{where}: input `{name}` must be a single `{expected}`"
            )
        if expected == "bool" and not _is_bool_default(target.default):
            raise MacroValidationError(
                f"task_dispatch.{where}: input `{name}` needs a boolean or null default"
            )
        if field_name == "bead_input" and target.default is UNSET:
            raise MacroValidationError(
                f"task_dispatch.{where}: input `{name}` must be optional "
                "(use `default: null`)"
            )


def task_dispatch_from_mapping(
    mapping: dict[str, Any] | None,
    inputs: list[InputArg],
    *,
    source_path: str | None = None,
) -> TaskDispatch | None:
    """Extract ``task_dispatch`` from a frontmatter/config mapping."""
    if not mapping:
        return None
    return parse_task_dispatch(
        mapping.get("task_dispatch"), inputs, source_path=source_path
    )


__all__ = [
    "TaskDispatch",
    "parse_task_dispatch",
    "task_dispatch_from_mapping",
    "validate_task_dispatch",
]
