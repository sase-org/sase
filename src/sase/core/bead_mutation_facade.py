"""Python facade for Rust-backed bead mutation operations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from sase.bead.model import (
    BeadTier,
    Dependency,
    Issue,
    IssueType,
    PhaseSize,
    Resolution,
)
from sase.bead.project import AlreadyReadyError, NotAPlanError
from sase.core.bead_wire import (
    issue_from_dict,
    issue_type_value,
    issues_from_list,
    phase_size_value,
    tier_value,
)
from sase.core.rust import optional_rust_binding, require_rust_binding
from sase.core.state_write_guard import assert_bead_store_write_sandboxed


def init_store(
    root_dir: Path | str,
    beads_dirname: str,
    *,
    issue_prefix: str,
    owner: str = "",
) -> dict[str, Any]:
    _guard_bead_store_write(Path(root_dir) / beads_dirname, "init_store")
    binding = require_rust_binding("bead_init_store")
    return dict(binding(str(root_dir), beads_dirname, issue_prefix, owner))


BEAD_CLOSE_REQUIRES_RETURN_CODE = "close_requires_return"
BEAD_CREATE_WIRE_SCHEMA_VERSION = 1


class IncompatibleBeadCreateBindingError(RuntimeError):
    """Raised when ``bead_create`` cannot preserve ``initial_attachments``.

    Older ``sase_core_rs`` bindings silently ignore unknown request keys and
    would drop the initial attachment manifest without failing the write.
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


class CloseRequiresReturnError(ValueError):
    """A ``done`` close refused for a missing bead return.

    Raised by :func:`_call_issue_operation` when the Rust core refuses with
    ``close_requires_return``. Carries the resolved bead ID and the core's
    teaching remedy verbatim so CLI surfaces exit 2 without matching prose.
    """

    def __init__(self, bead_id: str, message: str) -> None:
        super().__init__(message)
        self.bead_id = bead_id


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
    close_on_delegated_child: bool | None = None,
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
    _guard_bead_store_write(beads_dir, "create")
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
    payload = _call_issue_operation(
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
            **(
                {}
                if not close_on_delegated_child
                else {"close_on_delegated_child": True}
            ),
            "now": now,
        },
    )
    return _issue_payload(payload), payload


def update(
    beads_dir: Path | str,
    issue_id: str,
    **fields: Any,
) -> tuple[Issue, dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "update")
    binding = require_rust_binding("bead_update")
    fields = _normalize_patch_field_aliases(fields)
    payload = _call_issue_operation(binding, str(beads_dir), issue_id, fields)
    return _issue_payload(payload), payload


def update_many(
    beads_dir: Path | str,
    issue_ids: list[str],
    **fields: Any,
) -> tuple[list[Issue], dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "update_many")
    binding = require_rust_binding("bead_update_many")
    fields = _normalize_patch_field_aliases(fields)
    payload = _call_issue_operation(binding, str(beads_dir), issue_ids, fields)
    return issues_from_list(payload.get("issues", [])), payload


def append_note(
    beads_dir: Path | str,
    issue_id: str,
    entry: str,
    *,
    author: str | None = None,
    now: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> tuple[Issue, dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "append_note")
    binding = require_rust_binding("bead_append_note")
    payload = _call_issue_operation(
        binding, str(beads_dir), issue_id, entry, author, now, attachments
    )
    return _issue_payload(payload), payload


def edit_note(
    beads_dir: Path | str,
    issue_id: str,
    note_id: str,
    text: str,
    *,
    author: str | None = None,
    now: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> tuple[Issue, dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "edit_note")
    binding = require_rust_binding("bead_note_edit")
    payload = _call_issue_operation(
        binding, str(beads_dir), issue_id, note_id, text, author, now, attachments
    )
    return _issue_payload(payload), payload


def remove_note(
    beads_dir: Path | str,
    issue_id: str,
    note_id: str,
    *,
    author: str | None = None,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "remove_note")
    binding = require_rust_binding("bead_note_remove")
    payload = _call_issue_operation(
        binding, str(beads_dir), issue_id, note_id, author, now
    )
    return _issue_payload(payload), payload


def plus_one(
    beads_dir: Path | str,
    issue_id: str,
    *,
    reporter: str,
    note: str,
    refs: list[str] | tuple[str, ...] = (),
    now: str | None = None,
    observed_since: str | None = None,
    note_attachments: list[dict[str, Any]] | None = None,
) -> tuple[Issue, dict[str, Any]]:
    """Append one structured, independently attributed task report."""
    _guard_bead_store_write(beads_dir, "plus_one")
    binding = require_rust_binding("bead_plus_one")
    payload = _call_issue_operation(
        binding,
        str(beads_dir),
        issue_id,
        reporter,
        note,
        list(refs),
        now,
        observed_since,
        note_attachments,
    )
    return _issue_payload(payload), payload


def snooze(
    beads_dir: Path | str,
    issue_id: str,
    *,
    until: str,
    plus_ones: int | None = None,
    reason: str = "",
    actor: str,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    """Defer one task bead until ``until``, or until a +1 threshold."""
    _guard_bead_store_write(beads_dir, "snooze")
    binding = require_rust_binding("bead_snooze")
    payload = _call_issue_operation(
        binding,
        str(beads_dir),
        issue_id,
        until,
        plus_ones,
        reason,
        actor,
        now,
    )
    return _issue_payload(payload), payload


def cancel_snooze(
    beads_dir: Path | str,
    issue_id: str,
    *,
    actor: str,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    """Undo a snooze, returning the bead to ``ready``."""
    _guard_bead_store_write(beads_dir, "cancel_snooze")
    binding = require_rust_binding("bead_snooze_cancel")
    payload = _call_issue_operation(binding, str(beads_dir), issue_id, actor, now)
    return _issue_payload(payload), payload


def claim_for_agent_launch(
    beads_dir: Path | str,
    bead_id: str,
    agent_name: str,
    *,
    now: str | None = None,
    submitted_at: str | None = None,
    run_id: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "claim_for_agent_launch")
    binding = require_rust_binding("bead_claim_for_agent_launch")
    payload = _call_issue_operation(
        binding,
        str(beads_dir),
        bead_id,
        agent_name,
        now,
        submitted_at,
        run_id,
    )
    return _issue_payload(payload), payload


def claim_for_agent_wait(
    beads_dir: Path | str,
    bead_id: str,
    agent_name: str,
    *,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "claim_for_agent_wait")
    binding = require_rust_binding("bead_claim_for_agent_wait")
    payload = _call_issue_operation(
        binding,
        str(beads_dir),
        bead_id,
        agent_name,
        now,
    )
    return _issue_payload(payload), payload


def release_agent_claim(
    beads_dir: Path | str,
    bead_id: str,
    agent_name: str,
    *,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "release_agent_claim")
    binding = require_rust_binding("bead_release_agent_claim")
    payload = _call_issue_operation(
        binding,
        str(beads_dir),
        bead_id,
        agent_name,
        now,
    )
    return _issue_payload(payload), payload


def preclaim_epic_work(
    beads_dir: Path | str,
    epic_id: str,
    assignments: list[tuple[str, str]],
    *,
    land_agent_name: str | None,
    now: str | None = None,
) -> tuple[list[Issue], dict[str, Any]]:
    """Assign selected rendered phases and optionally the epic before launch."""
    _guard_bead_store_write(beads_dir, "preclaim_epic_work")
    binding = require_rust_binding("bead_preclaim_epic_work")
    payload = _call_issue_operation(
        binding,
        str(beads_dir),
        epic_id,
        [
            {"bead_id": bead_id, "agent_name": agent_name}
            for bead_id, agent_name in assignments
        ],
        land_agent_name,
        now,
    )
    return issues_from_list(payload.get("issues", [])), payload


def record_return(
    beads_dir: Path | str,
    issue_id: str,
    *,
    outcome: str,
    summary: str,
    verify: str,
    evidence: list[str] | tuple[str, ...] = (),
    no_evidence: str | None = None,
    recorded_by: str | None = None,
    run: str | None = None,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    """Record (or replace) a bead return on an open bead.

    Recording never changes status. Core stamps ``recorded_at``.
    """
    _guard_bead_store_write(beads_dir, "record_return")
    binding = require_rust_binding("bead_record_return")
    request: dict[str, Any] = {
        "outcome": outcome,
        "summary": summary,
        "verify": verify,
        "evidence": list(evidence),
    }
    if no_evidence is not None:
        request["no_evidence"] = no_evidence
    if recorded_by is not None:
        request["recorded_by"] = recorded_by
    if run is not None:
        request["run"] = run
    if now is not None:
        request["now"] = now
    payload = _call_issue_operation(binding, str(beads_dir), issue_id, request)
    return _issue_payload(payload), payload


def close(
    beads_dir: Path | str,
    issue_ids: list[str],
    *,
    reason: str | None = None,
    resolution: Resolution | str | None = None,
    force: bool = False,
    note: str | None = None,
    author: str | None = None,
    now: str | None = None,
    note_attachments: list[dict[str, Any]] | None = None,
    close_provenance: Mapping[str, Any] | None = None,
) -> tuple[list[Issue], dict[str, Any]]:
    """Close issues, recording ``author`` on the note and every close event.

    ``close_provenance`` stamps the stable host-run identity on the close
    event so a later terminal host-finalization failure can recover exactly
    this run's closes. ``None`` (the default) leaves the close unattributed:
    human and historical closes are never recovered.
    """
    _guard_bead_store_write(beads_dir, "close")
    binding = require_rust_binding("bead_close")
    resolution_value = (
        resolution.value if isinstance(resolution, Resolution) else resolution
    )
    payload = _call_issue_operation(
        binding,
        str(beads_dir),
        issue_ids,
        reason,
        resolution_value,
        force,
        now,
        note,
        author,
        note_attachments,
        dict(close_provenance) if close_provenance is not None else None,
    )
    return issues_from_list(payload.get("issues", [])), payload


def recover_failed_closes(
    beads_dir: Path | str,
    request: Mapping[str, Any],
) -> dict[str, Any]:
    """Reopen this run's standing ``done`` closes after a terminal failure.

    ``request`` carries the ``BeadFailedCloseRecoveryRequestWire`` fields:
    ``run_id``, ``failed_at``, ``failure_code``, ``evidence_locations``,
    a ``STITCH FAILED:``-prefixed ``note``, and ``actor``. Returns the
    recovery report with ``changed``, ``recovered``, ``already_applied``,
    ``skipped``, and ``reopened_ancestor_ids``.
    """
    _guard_bead_store_write(beads_dir, "recover_failed_closes")
    binding = require_rust_binding("bead_recover_failed_closes")
    return _call_issue_operation(binding, str(beads_dir), dict(request))


def open_issue(
    beads_dir: Path | str,
    issue_id: str,
    *,
    now: str | None = None,
    author: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    """Reopen a bead, recording ``author`` on every ``IssueOpened`` event.

    ``None`` (the default) falls back to the store owner, exactly as close
    does. Reopening an already-open bead is a no-op (``changed`` false).
    """
    _guard_bead_store_write(beads_dir, "open")
    binding = require_rust_binding("bead_open")
    payload = _call_issue_operation(binding, str(beads_dir), issue_id, now, author)
    return _issue_payload(payload), payload


def remove(
    beads_dir: Path | str,
    issue_id: str,
) -> tuple[list[Issue], dict[str, Any]]:
    return remove_many(beads_dir, [issue_id])


def remove_many(
    beads_dir: Path | str,
    issue_ids: list[str],
) -> tuple[list[Issue], dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "remove_many")
    binding = require_rust_binding("bead_remove_many")
    payload = _call_issue_operation(binding, str(beads_dir), issue_ids)
    return issues_from_list(payload.get("issues", [])), payload


def add_link(
    beads_dir: Path | str,
    issue_id: str,
    target_ref: str,
    relation: str,
    description: str,
    *,
    origin: str = "manual",
    direction: str = "out",
    uses: int = 1,
    now: str | None = None,
    operation_id: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "add_link")
    binding = require_rust_binding("bead_add_link")
    payload = _call_issue_operation(
        binding,
        str(beads_dir),
        issue_id,
        target_ref,
        relation,
        description,
        origin,
        direction,
        uses,
        now,
        operation_id,
    )
    return _issue_payload(payload), payload


def set_link_projections(
    beads_dir: Path | str,
    requests: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Install an ordered batch of bead-link projections under one core lock."""
    _guard_bead_store_write(beads_dir, "set_link_projections")
    binding = require_rust_binding("bead_set_link_projections")
    return _call_issue_operation(
        binding,
        str(beads_dir),
        [dict(request) for request in requests],
    )


def remove_link(
    beads_dir: Path | str,
    issue_id: str,
    target_ref: str,
    *,
    relation: str | None = None,
    direction: str = "out",
    now: str | None = None,
    operation_id: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "remove_link")
    binding = require_rust_binding("bead_remove_link")
    payload = _call_issue_operation(
        binding,
        str(beads_dir),
        issue_id,
        target_ref,
        relation,
        direction,
        now,
        operation_id,
    )
    return _issue_payload(payload), payload


def add_dependency(
    beads_dir: Path | str,
    issue_id: str,
    depends_on_id: str,
    *,
    now: str | None = None,
) -> tuple[Dependency, dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "add_dependency")
    binding = require_rust_binding("bead_dep_add")
    payload = _call_issue_operation(
        binding, str(beads_dir), issue_id, depends_on_id, now
    )
    dep = payload["dependency"]
    return (
        Dependency(
            issue_id=str(dep["issue_id"]),
            depends_on_id=str(dep["depends_on_id"]),
            created_at=str(dep.get("created_at", "")),
            created_by=str(dep.get("created_by", "")),
        ),
        payload,
    )


def remove_dependencies(
    beads_dir: Path | str,
    issue_id: str,
    depends_on_ids: list[str],
    *,
    now: str | None = None,
) -> tuple[list[Dependency], dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "remove_dependencies")
    binding = require_rust_binding("bead_dep_remove")
    payload = _call_issue_operation(
        binding, str(beads_dir), issue_id, depends_on_ids, now
    )
    return (
        [
            Dependency(
                issue_id=str(dep["issue_id"]),
                depends_on_id=str(dep["depends_on_id"]),
                created_at=str(dep.get("created_at", "")),
                created_by=str(dep.get("created_by", "")),
            )
            for dep in payload.get("dependencies", [])
        ],
        payload,
    )


def mark_ready_to_work(
    beads_dir: Path | str,
    epic_id: str,
    *,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "mark_ready_to_work")
    binding = require_rust_binding("bead_mark_ready_to_work")
    payload = _call_issue_operation(binding, str(beads_dir), epic_id, now)
    return _issue_payload(payload), payload


def unmark_ready_to_work(
    beads_dir: Path | str,
    epic_id: str,
    *,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    _guard_bead_store_write(beads_dir, "unmark_ready_to_work")
    binding = require_rust_binding("bead_unmark_ready_to_work")
    payload = _call_issue_operation(binding, str(beads_dir), epic_id, now)
    return _issue_payload(payload), payload


def export_jsonl(beads_dir: Path | str) -> dict[str, Any]:
    _guard_bead_store_write(beads_dir, "export_jsonl")
    binding = require_rust_binding("bead_export_jsonl")
    return dict(binding(str(beads_dir)))


def _guard_bead_store_write(beads_dir: Path | str, operation: str) -> None:
    assert_bead_store_write_sandboxed(beads_dir, operation=operation)


def _call_issue_operation(binding: Any, *args: Any) -> dict[str, Any]:
    try:
        return dict(binding(*args))
    except CloseRequiresReturnError:
        raise
    except ValueError as exc:
        message = str(exc)
        if BEAD_CLOSE_REQUIRES_RETURN_CODE in message:
            raise CloseRequiresReturnError(
                _close_requires_return_bead_id(message), message
            ) from exc
        if "Note not found:" in message:
            note_id = message.rsplit("Note not found:", 1)[-1].strip()
            raise KeyError(f"Note not found: {note_id}") from exc
        if "not_found:" in message or "Issue not found:" in message:
            issue_id = message.rsplit("Issue not found:", 1)[-1].strip()
            raise KeyError(f"Issue not found: {issue_id}") from exc
        if "not_a_plan:" in message:
            raise NotAPlanError(message.split("not_a_plan:", 1)[-1].strip()) from exc
        if "already_ready:" in message:
            raise AlreadyReadyError(
                message.split("already_ready:", 1)[-1].strip()
            ) from exc
        raise


def _close_requires_return_bead_id(message: str) -> str:
    """Extract the refused bead ID from a ``close_requires_return`` message.

    The core remedy names the bead as ``cannot done-close <id> without``; fall
    back to the raw message when that shape is absent so callers never lose
    the teaching text.
    """

    marker = "cannot done-close "
    if marker in message:
        tail = message.split(marker, 1)[1]
        return tail.split(" without", 1)[0].strip() or message.strip()
    return message.strip()


def _issue_payload(payload: dict[str, Any]) -> Issue:
    return issue_from_dict(payload["issue"])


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


__all__ = [
    "BEAD_CLOSE_REQUIRES_RETURN_CODE",
    "BEAD_CREATE_WIRE_SCHEMA_VERSION",
    "CloseRequiresReturnError",
    "IncompatibleBeadCreateBindingError",
    "add_dependency",
    "add_link",
    "append_note",
    "bead_create_supports_initial_attachments",
    "cancel_snooze",
    "claim_for_agent_launch",
    "claim_for_agent_wait",
    "close",
    "create",
    "export_jsonl",
    "init_store",
    "mark_ready_to_work",
    "open_issue",
    "preclaim_epic_work",
    "record_return",
    "recover_failed_closes",
    "release_agent_claim",
    "remove",
    "remove_dependencies",
    "remove_link",
    "remove_many",
    "set_link_projections",
    "snooze",
    "unmark_ready_to_work",
    "update",
    "update_many",
]
