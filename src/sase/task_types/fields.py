"""Create-time field parsing and validation for typed task beads."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sase.bead.model import Issue
from sase.cli_file_values import CliFileValueError, read_at_path_value
from sase.core.rust import require_rust_binding
from sase.task_types._snapshot import task_type_snapshot_entry as _snapshot_entry
from sase.task_types._validation import plain_task_type_spec
from sase.task_types.registry import get_task_type_registry

UNTYPED_TASK_TYPE = "untyped"

_FIELD_ASSIGNMENT_SEP = "="


class TaskTypeCreateError(ValueError):
    """A user-facing create-time task-type problem."""


def parse_field_args(raw_fields: Sequence[str] | None) -> dict[str, str]:
    """Parse repeatable ``k=v`` ``--field`` values.

    A value of the form ``@<path>`` is read from that file; ``@@`` stores a
    literal leading ``@``. Duplicate keys are an error rather than a silent
    last-wins.
    """

    parsed: dict[str, str] = {}
    for raw in raw_fields or ():
        key, value = _split_field_assignment(raw)
        if key in parsed:
            raise TaskTypeCreateError(f"duplicate --field key: {key}")
        parsed[key] = resolve_field_value(key, value)
    return parsed


def _close_policy_flag_for_spec(spec: Mapping[str, Any], key: str) -> bool:
    close = spec.get("close")
    if not isinstance(close, Mapping):
        return False
    return close.get(key) is True


def _close_policy_flag_for_slug(
    slug: str,
    key: str,
    *,
    registry: Any | None = None,
) -> bool:
    if not slug:
        return False
    resolved = get_task_type_registry() if registry is None else registry
    record = resolved.by_slug.get(slug)
    if record is None:
        return False
    return _close_policy_flag_for_spec(record.spec, key)


def close_requires_return_for_spec(spec: Mapping[str, Any]) -> bool:
    """Return whether a validated task-type spec stamps new beads for returns.

    Only an explicit ``close: {require_evidence: true}`` stamps. A missing
    ``close`` mapping, a missing key, or any non-``True`` value keeps the
    legacy default, so old beads and untyped creates never require a return.
    """

    return _close_policy_flag_for_spec(spec, "require_evidence")


def close_requires_return_for_slug(
    slug: str,
    *,
    registry: Any | None = None,
) -> bool:
    """Return whether new beads of *slug* stamp ``close_requires_return``.

    Looks the slug up without agent-creatable authorization so programmatic
    creates (the bridge path) receive the same policy the CLI stamps. Unknown
    slugs, untyped creates, and specs without an explicit opt-in return False.
    """

    return _close_policy_flag_for_slug(slug, "require_evidence", registry=registry)


def close_on_delegated_child_for_spec(spec: Mapping[str, Any]) -> bool:
    """Return whether a task-type spec allows delegated parent close rollup.

    Only an explicit ``close: {delegated_parent_close: true}`` stamps
    ``close_on_delegated_child``. Missing keys or non-``True`` values stay
    false so existing parent beads keep manual close semantics.
    """

    return _close_policy_flag_for_spec(spec, "delegated_parent_close")


def close_on_delegated_child_for_slug(
    slug: str,
    *,
    registry: Any | None = None,
) -> bool:
    """Return whether new beads of *slug* stamp ``close_on_delegated_child``.

    Uses the full registry without agent-creatable authorization so bridge
    creates and CLI creates share identical rollup semantics.
    """

    return _close_policy_flag_for_slug(
        slug, "delegated_parent_close", registry=registry
    )


def resolve_created_task_type(
    slug: str,
    fields: Mapping[str, str],
    *,
    registry: Any | None = None,
) -> tuple[str, dict[str, str]]:
    """Resolve, authorize, and validate one typed-task create.

    Returns the canonical slug and the stored field map. Bare untyped creates
    pass an empty *slug* and must not carry fields.
    """

    stored_fields = dict(fields)
    if not slug:
        listing = format_agent_creatable_type_listing(registry)
        message = "task beads require -T 'task(<slug>)'"
        if listing:
            message = f"{message}\n{listing}"
        raise TaskTypeCreateError(message)

    resolved = get_task_type_registry() if registry is None else registry
    record = resolved.by_slug.get(slug)
    if record is None:
        raise TaskTypeCreateError(_unknown_task_type_message(slug, resolved))
    if not record.agent_creatable:
        raise TaskTypeCreateError(_agent_create_refusal_message(slug, record.spec))
    problems = task_type_field_problems(record.spec, stored_fields)
    if problems:
        details = "\n".join(f"  {name}: {message}" for name, message in problems)
        raise TaskTypeCreateError(f"invalid task type fields:\n{details}")
    return record.task_type, stored_fields


def _agent_create_refusal_message(slug: str, spec: Mapping[str, Any]) -> str:
    """Return the create-refusal text for a non-agent-creatable type.

    Explicit ``create_refusal`` copy wins. Specs that omit it keep the
    historical ``when_to_use`` fallback so existing types do not break.
    """

    prefix = f"task type '{slug}' cannot be created by agents"
    create_refusal = str(spec.get("create_refusal") or "").strip()
    if create_refusal:
        return f"{prefix}.\n{create_refusal}"
    when_to_use = str(spec.get("when_to_use") or "").strip()
    if when_to_use:
        return f"{prefix}.\n{when_to_use}"
    return prefix


def issue_task_type_slug(task_type: str) -> str:
    """Return the filter/display slug for a stored ``task_type`` value."""

    return task_type if task_type else UNTYPED_TASK_TYPE


def issue_matches_task_types(task_type: str, wanted: Sequence[str]) -> bool:
    """Return whether a stored type matches one of the requested slugs."""

    if not wanted:
        return True
    current = issue_task_type_slug(task_type).casefold()
    return any(current == item.casefold() for item in wanted if item)


def task_type_fields_search_text(issue: Issue) -> str:
    """Join a bead's searchable typed values, one per line.

    Mirrors the ``task_type_fields`` search field in ``sase-core``: launch
    recipes (``sase_block``) and ``*_digest`` keys are excluded because they
    match short queries without telling the reader anything.
    """

    return "\n".join(
        value
        for key, value in issue.task_type_fields.items()
        if value.strip() and key != "sase_block" and not key.endswith("_digest")
    )


def _split_field_assignment(raw: str) -> tuple[str, str]:
    if _FIELD_ASSIGNMENT_SEP not in raw:
        raise TaskTypeCreateError(f"--field expects k=v, got {raw!r}")
    key, value = raw.split(_FIELD_ASSIGNMENT_SEP, 1)
    key = key.strip()
    if not key:
        raise TaskTypeCreateError(f"--field expects k=v, got {raw!r}")
    return key, value


def resolve_field_value(key: str, value: str, *, option: str = "--field") -> str:
    """Resolve one raw field value, reading ``@<path>`` from a file.

    *option* names the CLI flag to cite in the error when *value* is an
    ``@<path>`` reference to a file that does not exist. Pass an empty *key*
    when *option* already identifies exactly one field. ``@@`` stores a
    literal leading ``@``.
    """
    label = f"{option} {key}" if key else option
    try:
        return read_at_path_value(value, target=label)
    except CliFileValueError as exc:
        raise TaskTypeCreateError(str(exc)) from exc


def task_type_field_problems(
    spec: Mapping[str, Any],
    values: Mapping[str, str],
) -> list[tuple[str, str]]:
    """Return ``(field, message)`` pairs for every invalid value in *values*."""
    errors = require_rust_binding("validate_task_type_field_values")(
        plain_task_type_spec(spec),
        dict(values),
    )
    problems: list[tuple[str, str]] = []
    for error in errors or ():
        if isinstance(error, Mapping):
            field_name = str(error.get("field") or "")
            message = str(error.get("message") or error)
        else:
            field_name = ""
            message = str(error)
        problems.append((field_name or "field", message))
    return problems


def mutable_task_type_field_names(spec: Mapping[str, Any]) -> frozenset[str]:
    """Return the fields of one spec that a bridge or the host may change.

    A plugin can also import this to tell whether the installed SASE knows the
    ``mutable`` mark: an older one ignores the mark and refuses every edit.
    """

    return frozenset(
        str(field.get("name"))
        for field in spec.get("fields") or ()
        if isinstance(field, Mapping) and field.get("mutable") is True
    )


def check_task_type_field_edit(
    slug: str,
    current: Mapping[str, str],
    edited: Mapping[str, str],
) -> None:
    """Refuse an edit that changes more than the ``mutable`` fields of a type.

    *edited* is the complete new map, so a key that it leaves out is a change
    too. Raises ``ValueError`` naming each field that may not change, or whose
    new value the type does not accept.
    """

    changed = {
        key
        for key in current.keys() | edited.keys()
        if current.get(key) != edited.get(key)
    }
    if not changed:
        return
    record = get_task_type_registry().by_slug.get(slug)
    if record is None:
        raise ValueError(
            f"task type {slug!r} is not installed here, so its fields cannot change"
        )
    fixed = sorted(changed - mutable_task_type_field_names(record.spec))
    if fixed:
        raise ValueError(
            f"task type {slug!r} does not mark these fields mutable: {', '.join(fixed)}"
        )
    problems = [
        f"{name}: {message}"
        for name, message in task_type_field_problems(record.spec, edited)
        if name in changed
    ]
    if problems:
        raise ValueError(f"invalid task type fields: {'; '.join(problems)}")


def format_agent_creatable_type_listing(registry: Any | None = None) -> str:
    """Return slug-and-summary lines for the agent-creatable catalog."""

    resolved = get_task_type_registry() if registry is None else registry
    lines: list[str] = []
    for record in resolved.agent_creatable:
        summary = str(record.spec.get("summary") or "").strip()
        if summary:
            lines.append(f"  {record.task_type:<8} {summary}")
        else:
            lines.append(f"  {record.task_type}")
    return "\n".join(lines)


def required_task_type_field_names(spec: Mapping[str, Any]) -> tuple[str, ...]:
    """Return declared required field names for one spec, in spec order."""

    names: list[str] = []
    for field in spec.get("fields") or ():
        if not isinstance(field, Mapping):
            continue
        name = str(field.get("name") or "").strip()
        if name and field.get("required"):
            names.append(name)
    return tuple(names)


def _unknown_task_type_message(slug: str, registry: Any) -> str:
    available = ", ".join(record.task_type for record in registry.agent_creatable)
    lines = [f"unknown task type {slug!r}"]
    if available:
        lines.append(f"Available agent-creatable types: {available}")
    else:
        lines.append("No agent-creatable task types are installed")
    snapshot = _snapshot_entry(slug)
    if snapshot is not None:
        package = str(snapshot.get("package") or "").strip()
        if package and package != "sase":
            lines.append(
                f"task type {slug!r} is provided by {package}; "
                f"run `sase plugin install {package}`"
            )
    return "\n".join(lines)


__all__ = [
    "UNTYPED_TASK_TYPE",
    "TaskTypeCreateError",
    "check_task_type_field_edit",
    "close_on_delegated_child_for_slug",
    "close_on_delegated_child_for_spec",
    "close_requires_return_for_spec",
    "close_requires_return_for_slug",
    "format_agent_creatable_type_listing",
    "issue_matches_task_types",
    "issue_task_type_slug",
    "mutable_task_type_field_names",
    "parse_field_args",
    "required_task_type_field_names",
    "resolve_created_task_type",
    "resolve_field_value",
    "task_type_field_problems",
    "task_type_fields_search_text",
]
