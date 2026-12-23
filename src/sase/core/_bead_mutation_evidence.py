"""Rust-backed bead note and +1 evidence mutations."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sase.bead.model import Issue
from sase.core._bead_mutation_shared import (
    call_bead_mutation,
    guard_bead_store_write,
    issue_payload,
    resolve_event_writer,
)
from sase.core.rust import require_rust_binding


def append_note(
    beads_dir: Path | str,
    issue_id: str,
    entry: str,
    *,
    author: str | None = None,
    now: str | None = None,
    attachments: list[dict[str, Any]] | None = None,
) -> tuple[Issue, dict[str, Any]]:
    guard_bead_store_write(beads_dir, "append_note")
    binding = require_rust_binding("bead_append_note")
    origin, author = resolve_event_writer(author)
    payload = call_bead_mutation(
        binding,
        str(beads_dir),
        issue_id,
        entry,
        author,
        now,
        attachments,
        origin=origin,
    )
    return issue_payload(payload), payload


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
    guard_bead_store_write(beads_dir, "edit_note")
    binding = require_rust_binding("bead_note_edit")
    origin, author = resolve_event_writer(author)
    payload = call_bead_mutation(
        binding,
        str(beads_dir),
        issue_id,
        note_id,
        text,
        author,
        now,
        attachments,
        origin=origin,
    )
    return issue_payload(payload), payload


def remove_note(
    beads_dir: Path | str,
    issue_id: str,
    note_id: str,
    *,
    author: str | None = None,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    guard_bead_store_write(beads_dir, "remove_note")
    binding = require_rust_binding("bead_note_remove")
    origin, author = resolve_event_writer(author)
    payload = call_bead_mutation(
        binding, str(beads_dir), issue_id, note_id, author, now, origin=origin
    )
    return issue_payload(payload), payload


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
    guard_bead_store_write(beads_dir, "plus_one")
    binding = require_rust_binding("bead_plus_one")
    payload = call_bead_mutation(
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
    return issue_payload(payload), payload
