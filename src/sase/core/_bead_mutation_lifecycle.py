"""Rust-backed bead snooze, return, close, reopen, and readiness mutations."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.bead.model import BeadContribution, Issue, Resolution
from sase.core._bead_mutation_shared import (
    call_bead_mutation,
    guard_bead_store_write,
    issue_payload,
    resolve_event_writer,
)
from sase.core.bead_wire import issues_from_list
from sase.core.rust import require_rust_binding


def set_standing_pause(
    beads_dir: Path | str, issue_id: str, reason: str | None, *, now: str
) -> tuple[Issue, dict[str, Any]]:
    """Resume when reason is None, otherwise pause with that reason."""
    guard_bead_store_write(beads_dir, "standing_pause")
    if reason is None:
        binding = require_rust_binding("bead_standing_resume")
        payload = call_bead_mutation(binding, str(beads_dir), issue_id, now)
    else:
        binding = require_rust_binding("bead_standing_pause")
        payload = call_bead_mutation(binding, str(beads_dir), issue_id, reason, now)
    return issue_payload(payload), payload


def start_standing_run(
    beads_dir: Path | str, request: Mapping[str, Any]
) -> tuple[Issue, dict[str, Any]]:
    """Create the run for ``external_ref``, or return the one it already has."""
    guard_bead_store_write(beads_dir, "standing_start")
    binding = require_rust_binding("bead_standing_start")
    payload = call_bead_mutation(binding, str(beads_dir), dict(request))
    return issue_payload(payload), payload


def hold_standing_run(
    beads_dir: Path | str, external_ref: str
) -> tuple[Issue, dict[str, Any]]:
    """Make the standing task depend on its open run. Safe to repeat."""
    guard_bead_store_write(beads_dir, "standing_hold")
    binding = require_rust_binding("bead_standing_hold")
    payload = call_bead_mutation(binding, str(beads_dir), external_ref)
    return issue_payload(payload), payload


def settle_standing_run(
    beads_dir: Path | str, run_id: str, request: Mapping[str, Any]
) -> tuple[Issue, dict[str, Any]]:
    """Record a run's verdict and return, close it, and release its hold."""
    guard_bead_store_write(beads_dir, "standing_settle")
    binding = require_rust_binding("bead_standing_settle")
    payload = call_bead_mutation(binding, str(beads_dir), run_id, dict(request))
    return issue_payload(payload), payload


def store_reviewed_verdict(
    beads_dir: Path | str, issue_id: str, request: Mapping[str, Any]
) -> tuple[Issue, dict[str, Any]]:
    """Store the verdict on the closed bead of a reviewed run. Safe to repeat."""
    guard_bead_store_write(beads_dir, "reviewed_verdict")
    binding = require_rust_binding("bead_store_reviewed_verdict")
    payload = call_bead_mutation(
        binding, str(beads_dir), issue_id, dict(request), origin="host"
    )
    return issue_payload(payload), payload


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
    guard_bead_store_write(beads_dir, "snooze")
    binding = require_rust_binding("bead_snooze")
    payload = call_bead_mutation(
        binding,
        str(beads_dir),
        issue_id,
        until,
        plus_ones,
        reason,
        actor,
        now,
    )
    return issue_payload(payload), payload


def cancel_snooze(
    beads_dir: Path | str,
    issue_id: str,
    *,
    actor: str,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    """Undo a snooze, returning the bead to ``ready``."""
    guard_bead_store_write(beads_dir, "cancel_snooze")
    binding = require_rust_binding("bead_snooze_cancel")
    payload = call_bead_mutation(binding, str(beads_dir), issue_id, actor, now)
    return issue_payload(payload), payload


def record_return(
    beads_dir: Path | str,
    issue_id: str,
    *,
    outcome: str,
    summary: str,
    verify: str,
    evidence: list[str] | tuple[str, ...] = (),
    no_evidence: str | None = None,
    answer_digest: str | None = None,
    recorded_by: str | None = None,
    run: str | None = None,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    """Record (or replace) a bead return on an open bead.

    Recording never changes status. Core stamps ``recorded_at``, and keeps
    the replaced return's answer receipt when *answer_digest* is omitted.
    """
    guard_bead_store_write(beads_dir, "record_return")
    binding = require_rust_binding("bead_record_return")
    request: dict[str, Any] = {
        "outcome": outcome,
        "summary": summary,
        "verify": verify,
        "evidence": list(evidence),
    }
    if no_evidence is not None:
        request["no_evidence"] = no_evidence
    if answer_digest is not None:
        request["answer_digest"] = answer_digest
    if recorded_by is not None:
        request["recorded_by"] = recorded_by
    if run is not None:
        request["run"] = run
    if now is not None:
        request["now"] = now
    payload = call_bead_mutation(binding, str(beads_dir), issue_id, request)
    return issue_payload(payload), payload


def record_contribution(
    beads_dir: Path | str,
    issue_id: str,
    contribution: BeadContribution,
) -> tuple[Issue, dict[str, Any]]:
    """Save what one follower of a bead did, also after the bead closed.

    Replaces the agent's earlier contribution and changes nothing else on the
    bead. Saving the same one again writes no event. The event is the host's,
    so no agent is told to read it.
    """
    guard_bead_store_write(beads_dir, "record_contribution")
    binding = require_rust_binding("bead_record_contribution")
    request: dict[str, Any] = {
        "agent": contribution.agent,
        "outcome": contribution.outcome.value,
        "summary": contribution.summary,
        "model": contribution.model,
        "started_at": contribution.started_at,
        "finished_at": contribution.finished_at,
        "tries": contribution.tries,
        "refs": list(contribution.refs),
        "more_refs": contribution.more_refs,
        "unread": list(contribution.unread),
    }
    if cause := contribution.cause:
        request["cause"] = {"kind": cause.kind, "text": cause.text}
    payload = call_bead_mutation(
        binding, str(beads_dir), issue_id, request, origin="host"
    )
    return issue_payload(payload), payload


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
    keep_agents: bool = False,
) -> tuple[list[Issue], dict[str, Any]]:
    """Close issues, recording ``author`` on the note and every close event.

    ``close_provenance`` stamps the stable host-run identity on the close
    event so a later terminal host-finalization failure can recover exactly
    this run's closes. ``None`` (the default) leaves the close unattributed:
    human and historical closes are never recovered.

    ``keep_agents`` saves on every close event in the batch that a cancel must
    not stop the beads' agents.
    """
    guard_bead_store_write(beads_dir, "close")
    binding = require_rust_binding("bead_close")
    resolution_value = (
        resolution.value if isinstance(resolution, Resolution) else resolution
    )
    origin, author = resolve_event_writer(author)
    payload = call_bead_mutation(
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
        origin=origin,
        # Sent only when set, so a close needs no newer core than before.
        **({"keep_agents": True} if keep_agents else {}),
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
    guard_bead_store_write(beads_dir, "recover_failed_closes")
    binding = require_rust_binding("bead_recover_failed_closes")
    return call_bead_mutation(binding, str(beads_dir), dict(request), origin="host")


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
    guard_bead_store_write(beads_dir, "open")
    binding = require_rust_binding("bead_open")
    origin, author = resolve_event_writer(author)
    payload = call_bead_mutation(
        binding, str(beads_dir), issue_id, now, author, origin=origin
    )
    return issue_payload(payload), payload


def mark_ready_to_work(
    beads_dir: Path | str,
    epic_id: str,
    *,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    guard_bead_store_write(beads_dir, "mark_ready_to_work")
    binding = require_rust_binding("bead_mark_ready_to_work")
    payload = call_bead_mutation(binding, str(beads_dir), epic_id, now)
    return issue_payload(payload), payload


def unmark_ready_to_work(
    beads_dir: Path | str,
    epic_id: str,
    *,
    now: str | None = None,
) -> tuple[Issue, dict[str, Any]]:
    guard_bead_store_write(beads_dir, "unmark_ready_to_work")
    binding = require_rust_binding("bead_unmark_ready_to_work")
    payload = call_bead_mutation(binding, str(beads_dir), epic_id, now)
    return issue_payload(payload), payload
