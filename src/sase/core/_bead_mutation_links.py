"""Rust-backed bead link and dependency mutations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from sase.bead.model import Dependency, Issue
from sase.core._bead_mutation_shared import (
    call_bead_mutation,
    call_issue_operation,
    guard_bead_store_write,
    issue_payload,
)
from sase.core.rust import require_rust_binding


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
    guard_bead_store_write(beads_dir, "add_link")
    binding = require_rust_binding("bead_add_link")
    payload = call_issue_operation(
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
    return issue_payload(payload), payload


def set_link_projections(
    beads_dir: Path | str,
    requests: Sequence[Mapping[str, Any]],
) -> dict[str, Any]:
    """Install an ordered batch of bead-link projections under one core lock."""
    guard_bead_store_write(beads_dir, "set_link_projections")
    binding = require_rust_binding("bead_set_link_projections")
    return call_bead_mutation(
        binding,
        str(beads_dir),
        [dict(request) for request in requests],
        origin="host",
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
    guard_bead_store_write(beads_dir, "remove_link")
    binding = require_rust_binding("bead_remove_link")
    payload = call_issue_operation(
        binding,
        str(beads_dir),
        issue_id,
        target_ref,
        relation,
        direction,
        now,
        operation_id,
    )
    return issue_payload(payload), payload


def add_dependency(
    beads_dir: Path | str,
    issue_id: str,
    depends_on_id: str,
    *,
    now: str | None = None,
) -> tuple[Dependency, dict[str, Any]]:
    guard_bead_store_write(beads_dir, "add_dependency")
    binding = require_rust_binding("bead_dep_add")
    payload = call_bead_mutation(binding, str(beads_dir), issue_id, depends_on_id, now)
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
    guard_bead_store_write(beads_dir, "remove_dependencies")
    binding = require_rust_binding("bead_dep_remove")
    payload = call_bead_mutation(binding, str(beads_dir), issue_id, depends_on_ids, now)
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
