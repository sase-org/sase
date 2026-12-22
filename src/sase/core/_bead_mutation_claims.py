"""Rust-backed bead claim, release, and epic preclaim mutations."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sase.bead.model import Issue
from sase.core._bead_mutation_shared import (
    call_issue_operation,
    guard_bead_store_write,
    issue_payload,
)
from sase.core.bead_wire import issues_from_list
from sase.core.rust import require_rust_binding


def claim_for_agent_launch(
    beads_dir: Path | str,
    bead_id: str,
    agent_name: str,
    *,
    now: str | None = None,
    submitted_at: str | None = None,
    run_id: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    guard_bead_store_write(beads_dir, "claim_for_agent_launch")
    binding = require_rust_binding("bead_claim_for_agent_launch")
    payload = call_issue_operation(
        binding,
        str(beads_dir),
        bead_id,
        agent_name,
        now,
        submitted_at,
        run_id,
    )
    return issue_payload(payload), payload


def claim_for_agent_wait(
    beads_dir: Path | str,
    bead_id: str,
    agent_name: str,
    *,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    guard_bead_store_write(beads_dir, "claim_for_agent_wait")
    binding = require_rust_binding("bead_claim_for_agent_wait")
    payload = call_issue_operation(
        binding,
        str(beads_dir),
        bead_id,
        agent_name,
        now,
    )
    return issue_payload(payload), payload


def release_agent_claim(
    beads_dir: Path | str,
    bead_id: str,
    agent_name: str,
    *,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    guard_bead_store_write(beads_dir, "release_agent_claim")
    binding = require_rust_binding("bead_release_agent_claim")
    payload = call_issue_operation(
        binding,
        str(beads_dir),
        bead_id,
        agent_name,
        now,
    )
    return issue_payload(payload), payload


def preclaim_epic_work(
    beads_dir: Path | str,
    epic_id: str,
    assignments: list[tuple[str, str]],
    *,
    land_agent_name: str | None,
    now: str | None = None,
) -> tuple[list[Issue], dict[str, Any]]:
    """Assign selected rendered phases and optionally the epic before launch."""
    guard_bead_store_write(beads_dir, "preclaim_epic_work")
    binding = require_rust_binding("bead_preclaim_epic_work")
    payload = call_issue_operation(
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
