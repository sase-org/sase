"""Rust-backed store init, export, and bead create, update, and remove."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from sase.bead.changes.origin import BeadEventOrigin
from sase.bead.model import BeadTier, BeadWorksOn, Issue, IssueType, PhaseSize
from sase.core._bead_mutation_shared import (
    call_bead_mutation,
    guard_bead_store_write,
    issue_payload,
    resolve_event_writer,
)
from sase.core.bead_wire import (
    issue_type_value,
    issues_from_list,
    phase_size_value,
    tier_value,
)
from sase.core.rust import optional_rust_binding, require_rust_binding

BEAD_CREATE_WIRE_SCHEMA_VERSION = 1


class IncompatibleBeadCreateBindingError(RuntimeError):
    """Raised when ``bead_create`` cannot store part of the request.

    Older ``sase_core_rs`` bindings silently ignore unknown request keys, so
    they would drop ``initial_attachments`` or ``works_on`` without failing
    the write.
    """


def bead_create_supports_initial_attachments() -> bool:
    """Return whether ``sase_core_rs`` accepts ``initial_attachments`` on create."""
    probe = optional_rust_binding("bead_create_supports_initial_attachments")
    if not callable(probe):
        return False
    try:
        if not bool(probe()):
            return False
    except Exception:
        return False
    version_probe = optional_rust_binding("bead_create_wire_schema_version")
    if callable(version_probe):
        try:
            return int(version_probe()) >= BEAD_CREATE_WIRE_SCHEMA_VERSION
        except Exception:
            return False
    return True


def bead_create_supports_works_on() -> bool:
    """Return whether ``sase_core_rs`` stores ``works_on`` on create."""
    probe = optional_rust_binding("bead_create_supports_works_on")
    return callable(probe) and bool(probe())


def require_bead_create_works_on() -> None:
    """Raise unless ``sase_core_rs`` stores ``works_on`` on create.

    An older core would create a run that works on nothing.
    """
    if not bead_create_supports_works_on():
        raise IncompatibleBeadCreateBindingError(
            "this sase_core_rs cannot store the bead that a run works on; "
            "run `sase update`, or rebuild it with `just install-venv`."
        )


def init_store(
    root_dir: Path | str,
    beads_dirname: str,
    *,
    issue_prefix: str,
    owner: str = "",
) -> dict[str, Any]:
    guard_bead_store_write(Path(root_dir) / beads_dirname, "init_store")
    binding = require_rust_binding("bead_init_store")
    return dict(binding(str(root_dir), beads_dirname, issue_prefix, owner))


def create(
    beads_dir: Path | str,
    *,
    title: str,
    issue_type: IssueType,
    tier: BeadTier | str | None = None,
    parent_id: str | None = None,
    description: str = "",
    notes: str = "",
    initial_attachments: Sequence[Mapping[str, Any]] | None = None,
    design: str = "",
    refs: list[str] | tuple[str, ...] = (),
    assignee: str = "",
    patch_name: str | int | None = None,
    patch_bug_id: str | int | None = None,
    changespec_name: str | int | None = "",
    changespec_bug_id: str | int | None = "",
    external_ref: str | int | None = "",
    model: str = "",
    size: PhaseSize | str | None = None,
    created_by: str | None = None,
    task_type: str = "",
    task_type_fields: dict[str, str] | None = None,
    creation_reason: str | None = None,
    expect_commit: bool | None = None,
    close_requires_return: bool | None = None,
    close_requires_answer: bool | None = None,
    close_on_delegated_child: bool | None = None,
    works_on: BeadWorksOn | None = None,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    manifest: list[dict[str, Any]] | None = (
        None
        if initial_attachments is None
        else [dict(item) for item in initial_attachments]
    )
    # Probe capability only when attachments are supplied so plain bead creates
    # stay a single Rust binding call without extra probe overhead.
    if manifest and not bead_create_supports_initial_attachments():
        raise IncompatibleBeadCreateBindingError(
            "sase_core_rs bead_create does not support initial_attachments; "
            "upgrade sase-core-rs or rebuild with `just install-venv`."
        )
    if works_on is not None:
        require_bead_create_works_on()
    guard_bead_store_write(beads_dir, "create")
    binding = require_rust_binding("bead_create")
    changespec_name = _resolve_patch_alias(
        patch_name,
        changespec_name,
        canonical_name="patch_name",
        legacy_name="changespec_name",
    )
    changespec_bug_id = _resolve_patch_alias(
        patch_bug_id,
        changespec_bug_id,
        canonical_name="patch_bug_id",
        legacy_name="changespec_bug_id",
    )
    payload = call_bead_mutation(
        binding,
        str(beads_dir),
        {
            "title": title,
            "issue_type": issue_type_value(issue_type),
            "tier": None if tier is None else tier_value(tier),
            "parent_id": parent_id,
            "description": description,
            "notes": notes,
            **({"initial_attachments": manifest} if manifest else {}),
            "design": design,
            "refs": list(refs),
            "assignee": assignee,
            "changespec_name": _optional_text(changespec_name),
            "changespec_bug_id": _optional_text(changespec_bug_id),
            "external_ref": _optional_text(external_ref),
            "model": model,
            "size": None if size is None else phase_size_value(size),
            "created_by": created_by,
            "task_type": task_type or None,
            "task_type_fields": dict(task_type_fields or {}),
            "creation_reason": creation_reason,
            # Sent only when set, so a request keeps its released shape
            # unless a plan phase actually opts out.
            **({} if expect_commit is None else {"expect_commit": expect_commit}),
            # Only an explicit True stamps close policies; None (every
            # released client) and False keep the legacy default.
            **({} if not close_requires_return else {"close_requires_return": True}),
            **({} if not close_requires_answer else {"close_requires_answer": True}),
            **(
                {}
                if not close_on_delegated_child
                else {"close_on_delegated_child": True}
            ),
            **(
                {}
                if works_on is None
                else {
                    "works_on": {
                        "bead_id": works_on.bead_id,
                        "close": works_on.close,
                    }
                }
            ),
            "now": now,
        },
    )
    return issue_payload(payload), payload


def update(
    beads_dir: Path | str,
    issue_id: str,
    **fields: Any,
) -> tuple[Issue, dict[str, Any]]:
    guard_bead_store_write(beads_dir, "update")
    binding = require_rust_binding("bead_update")
    fields = _normalize_patch_field_aliases(fields)
    origin = _name_acting_agent(fields)
    payload = call_bead_mutation(
        binding, str(beads_dir), issue_id, fields, origin=origin
    )
    return issue_payload(payload), payload


def update_many(
    beads_dir: Path | str,
    issue_ids: list[str],
    **fields: Any,
) -> tuple[list[Issue], dict[str, Any]]:
    guard_bead_store_write(beads_dir, "update_many")
    binding = require_rust_binding("bead_update_many")
    fields = _normalize_patch_field_aliases(fields)
    origin = _name_acting_agent(fields)
    payload = call_bead_mutation(
        binding, str(beads_dir), issue_ids, fields, origin=origin
    )
    return issues_from_list(payload.get("issues", [])), payload


def remove(
    beads_dir: Path | str,
    issue_id: str,
) -> tuple[list[Issue], dict[str, Any]]:
    return remove_many(beads_dir, [issue_id])


def remove_many(
    beads_dir: Path | str,
    issue_ids: list[str],
) -> tuple[list[Issue], dict[str, Any]]:
    guard_bead_store_write(beads_dir, "remove_many")
    binding = require_rust_binding("bead_remove_many")
    payload = call_bead_mutation(binding, str(beads_dir), issue_ids)
    return issues_from_list(payload.get("issues", [])), payload


def export_jsonl(beads_dir: Path | str) -> dict[str, Any]:
    guard_bead_store_write(beads_dir, "export_jsonl")
    binding = require_rust_binding("bead_export_jsonl")
    return dict(binding(str(beads_dir)))


def _name_acting_agent(fields: dict[str, Any]) -> BeadEventOrigin:
    """Record an acting agent as the update's actor; return the origin to stamp."""
    origin, actor = resolve_event_writer(fields.get("actor"))
    if actor is not None:
        fields["actor"] = actor
    return origin


def _optional_text(value: str | int | bool | None) -> str:
    return "" if value is None else str(value)


def _resolve_patch_alias(
    canonical_value: str | int | bool | None,
    legacy_value: str | int | bool | None,
    *,
    canonical_name: str,
    legacy_name: str,
) -> str:
    legacy_text = _optional_text(legacy_value)
    if canonical_value is None:
        return legacy_text
    canonical_text = _optional_text(canonical_value)
    if canonical_text and legacy_text and canonical_text != legacy_text:
        raise ValueError(f"{canonical_name} conflicts with {legacy_name}")
    return canonical_text or legacy_text


def _normalize_patch_field_aliases(
    fields: dict[str, Any],
) -> dict[str, Any]:
    normalized = dict(fields)
    for canonical_name, legacy_name in (
        ("patch_name", "changespec_name"),
        ("patch_bug_id", "changespec_bug_id"),
    ):
        canonical_value = normalized.pop(canonical_name, None)
        if canonical_value is None:
            continue
        normalized[legacy_name] = _resolve_patch_alias(
            canonical_value,
            normalized.get(legacy_name),
            canonical_name=canonical_name,
            legacy_name=legacy_name,
        )
    return normalized
