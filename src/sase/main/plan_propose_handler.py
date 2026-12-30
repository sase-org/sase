"""Handler for ``sase plan propose <plan_file>``."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any, NoReturn, cast

from sase.agent.pending_handoff_write import PendingHandoffError, handoff_guard
from sase.main._plan_propose_archive import (
    PlanArchiveError,
    archive_fallback_plan_draft,
    archive_plan_draft,
    publish_plan_archive_links,
)
from sase.main._plan_propose_validation import validate_plan_text

__all__ = [
    "PlanArchiveError",
    "archive_fallback_plan_draft",
    "handle_plan_propose_command",
]


def _read_agent_meta_associations(artifacts_dir: str) -> dict[str, str]:
    """Read durable bead-work associations for the proposing agent."""
    try:
        raw_meta = json.loads(
            (Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    if not isinstance(raw_meta, dict):
        return {}

    associations: dict[str, str] = {}
    for key in ("phase_bead_id", "epic_bead_id", "epic_plan_ref", "bead_id"):
        value = raw_meta.get(key)
        if isinstance(value, str) and (stripped := value.strip()):
            associations[key] = stripped
    return associations


def _touch_turn_refresh_pulse_for_artifacts_dir(artifacts_dir: str) -> None:
    """Nudge artifact watchers after a staged plan handoff mutation."""
    try:
        from sase.turns.settlement import (
            project_name_from_artifacts_dir,
            touch_turn_refresh_pulse,
        )

        touch_turn_refresh_pulse(project_name_from_artifacts_dir(artifacts_dir))
    except Exception:  # noqa: BLE001 - a refresh pulse must never fail the handoff.
        pass


def _proposal_bead_inputs(artifacts_dir: str) -> dict[str, str]:
    """Read bead-work associations for the proposing agent.

    Every field keeps the same env-then-durable-metadata fallback the
    proposal stamps use. Returned values are stripped and may be empty.
    """
    from sase.bead.work import (
        SASE_BEAD_ID_ENV,
        SASE_EPIC_BEAD_ID_ENV,
        SASE_EPIC_PLAN_REF_ENV,
        SASE_PHASE_BEAD_ID_ENV,
    )
    from sase.bead.assigned_bead import resolve_assigned_bead_id

    meta_associations = _read_agent_meta_associations(artifacts_dir)
    phase_bead = os.environ.get(
        SASE_PHASE_BEAD_ID_ENV, ""
    ).strip() or meta_associations.get("phase_bead_id", "")
    epic_bead = os.environ.get(
        SASE_EPIC_BEAD_ID_ENV, ""
    ).strip() or meta_associations.get("epic_bead_id", "")
    parent_plan = os.environ.get(
        SASE_EPIC_PLAN_REF_ENV, ""
    ).strip() or meta_associations.get("epic_plan_ref", "")
    agent_bead = os.environ.get(SASE_BEAD_ID_ENV, "").strip() or meta_associations.get(
        "bead_id", ""
    )
    active_bead = (
        phase_bead
        or epic_bead
        or resolve_assigned_bead_id(artifacts_dir=artifacts_dir)
        or ""
    )
    return {
        "phase_bead": phase_bead,
        "epic_bead": epic_bead,
        "parent_plan": parent_plan,
        "agent_bead": agent_bead,
        "active_bead": active_bead,
    }


def handle_plan_propose_command(
    plan_file: str,
    *,
    forward_category: str | None = None,
) -> NoReturn:
    """Submit a plan file for approval (used by /sase_plan skill).

    Admission, the unread bead change check, and reservation happen before any
    plan archive or artifact-link mutation; the validated proposal is staged for
    host adoption.
    """
    try:
        artifacts_dir = handoff_guard(command="sase plan propose")
    except PendingHandoffError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    from sase.bead.changes.gates import refuse_unread_changes

    if refuse_unread_changes("sase plan propose"):
        sys.exit(1)

    from sase.agent.staged_handoff import (
        StagedHandoffError,
        acquire_staging_reservation,
        release_staging_reservation,
    )

    try:
        reservation_id = acquire_staging_reservation(
            artifacts_dir=artifacts_dir,
            command="sase plan propose",
        )
    except StagedHandoffError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    try:
        _handle_plan_propose_after_guard(
            plan_file,
            artifacts_dir=artifacts_dir,
            reservation_id=reservation_id,
            forward_category=forward_category,
        )
    finally:
        if reservation_id is not None:
            release_staging_reservation(
                reservation_id,
                artifacts_dir=artifacts_dir,
            )


def _handle_plan_propose_after_guard(
    plan_file: str,
    *,
    artifacts_dir: str,
    reservation_id: str,
    forward_category: str | None = None,
) -> NoReturn:
    """Validate and publish a proposal after reserving its handoff slot."""

    # Validate plan file exists
    plan_path = Path(plan_file).resolve()
    if not plan_path.is_file():
        print(f"Error: plan file not found: {plan_file}", file=sys.stderr)
        sys.exit(1)
    try:
        original = plan_path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        print(f"Error: cannot read plan file: {exc}", file=sys.stderr)
        sys.exit(1)

    # Validate before formatting or making any queue-related mutation.  A
    # pinned tier selects coverage, so the core validator emits its
    # authoritative tier-mismatch diagnostic and target schema; a cross-tier
    # pin parks the plan for review.
    from sase.main.plan_approve_handler import (
        get_auto_plan_approval_action,
        get_auto_plan_approval_argument,
    )
    from sase.main.plan_validate_render import (
        render_validation_human,
        render_validation_warnings,
    )
    from sase.output import error_console
    from sase.sdd.artifact_link_inlet import (
        ArtifactLinkFrontmatterInletError,
        parse_plan_artifact_link_inlet,
        validate_plan_artifact_link_inlet,
    )
    from sase.sdd.plan_tiers import read_plan_tier
    from sase.sdd.plan_validate import plan_frontmatter_schema

    authored_tier = read_plan_tier(plan_path)
    target_tier = authored_tier or "tale"
    try:
        link_inlet = parse_plan_artifact_link_inlet(original)
        validate_plan_artifact_link_inlet(link_inlet)
    except ArtifactLinkFrontmatterInletError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
    validation = validate_plan_text(original, target_tier, artifacts_dir)
    _filtered_schema = plan_frontmatter_schema(target_tier)
    if not validation.ok:
        render_validation_human(
            validation,
            tier=target_tier,
            path=plan_file,
            schema=_filtered_schema,
            console=error_console,
        )
        sys.exit(1)
    render_validation_warnings(validation, path=plan_file, console=error_console)

    # Stage-time floor check: a below-floor draft converts to a pipe
    # escalation before any %auto handling, formatting, archiving, bead
    # association, or artifact-link side effect. An invalid plan still
    # errors back to its author above.
    from sase.agent.escalation_stage import (
        PlanStagedDecision,
        stage_plan_handoff,
    )
    from sase.agent.staged_handoff import (
        StagedHandoffError as _StagedHandoffError,
        build_plan_staged_record as _build_plan_staged_record,
        write_staged_handoff as _write_staged_handoff,
    )

    bead_inputs = _proposal_bead_inputs(artifacts_dir)
    if target_tier == "legend":
        # Legends are never nested: a phase- or plan-bead parent (active or
        # explicit frontmatter) parks the proposal before any floor check.
        from sase.main._plan_propose_nesting import (
            NESTED_LEGEND_CODE,
            nested_legend_proposal_error,
        )

        nested_error = nested_legend_proposal_error(
            target_tier=target_tier,
            active_bead=bead_inputs["active_bead"],
            parent_bead=getattr(validation.plan, "parent_bead", None),
        )
        if nested_error is not None:
            print(
                f"Error [{NESTED_LEGEND_CODE}]: {nested_error}",
                file=sys.stderr,
            )
            sys.exit(1)
    if target_tier == "legend":
        plan_trigger = "legend_plan"
    else:
        plan_trigger = "epic_plan" if target_tier == "epic" else "tale_plan"
    plan_decision: PlanStagedDecision = stage_plan_handoff(
        artifacts_dir=artifacts_dir,
        trigger=plan_trigger,
        draft_path=str(plan_path),
        tier=target_tier,
        bead_association={
            key: bead_inputs[key]
            for key in ("phase_bead", "epic_bead", "parent_plan", "agent_bead")
        },
        forward_category=forward_category,
    )
    if plan_decision.record is not None:
        try:
            _write_staged_handoff(
                plan_decision.record,
                artifacts_dir=artifacts_dir,
                command="sase plan propose",
                reservation_id=reservation_id,
            )
        except _StagedHandoffError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        _touch_turn_refresh_pulse_for_artifacts_dir(artifacts_dir)
        print(plan_decision.message)
        sys.exit(0)
    plan_extras = dict(plan_decision.extras)

    auto_action = get_auto_plan_approval_action()
    auto_argument = get_auto_plan_approval_argument()
    if auto_argument is None and auto_action in {"tale", "epic"}:
        auto_argument = auto_action
    from sase._plan_gate_metadata import (
        effective_plan_auto_argument,
        plan_auto_covers_tier,
    )
    from sase.plan_gate import PlanGateTier

    auto_applies = auto_action is not None and plan_auto_covers_tier(
        cast(PlanGateTier, target_tier),
        effective_plan_auto_argument(auto_action, auto_argument),
    )
    if validation.plan is not None and getattr(
        validation.plan, "decisions", cast(Any, ())
    ):
        from sase.sdd.plan_decisions import count_memory as _count_memory

        _n = len(getattr(validation.plan, "decisions", cast(Any, ())))
        _m = _count_memory(getattr(validation.plan, "decisions", cast(Any, ())))
        print(f"Plan Decisions: {_n} (🧠 {_m})")
        if auto_applies:
            print("auto-approved: every decision takes its default")
    if auto_action is not None:
        from sase.notification_gates.models import GateError
        from sase.plan_gate import validate_plan_auto_argument

        try:
            validate_plan_auto_argument(
                cast(PlanGateTier, target_tier),
                auto_argument,
            )
        except GateError as exc:
            print(
                f"Error [{exc.code.replace('_', '-')}]: {exc}",
                file=sys.stderr,
            )
            sys.exit(1)
        if not auto_applies:
            display = auto_argument or auto_action or ""
            print(
                f"`%auto:{display}` does not cover {target_tier} plans; "
                "this plan waits for review"
            )

    # Plans proposed from bead work inherit managed associations from the
    # proposing agent's active bead: its phase bead, else its epic bead, else
    # the bead the agent itself is working.  The runner intentionally pops the
    # epic-work env vars in ``epic_work_metadata_from_env`` before spawning the
    # CLI while leaving ``SASE_BEAD_ID`` available for commit attribution, so
    # every field keeps the same env-then-durable-metadata fallback.  Tales
    # record the active bead and parent epic plan; child epics record the
    # active bead as ``parent_bead`` and the same parent plan.
    # (``bead_inputs`` was read before the floor check so an escalated draft
    # carries the same associations to its successor.)
    try:
        archived_path = archive_plan_draft(
            draft_path=plan_path,
            content_text=link_inlet.content_without_inlet,
            restore_text=original,
            target_tier=target_tier,
            artifacts_dir=artifacts_dir,
            authored_validation=validation,
            phase_bead=bead_inputs["phase_bead"],
            epic_bead=bead_inputs["epic_bead"],
            parent_plan=bead_inputs["parent_plan"],
            agent_bead=bead_inputs["agent_bead"],
        )
    except PlanArchiveError as exc:
        prefix = "" if exc.already_prefixed else "Error: "
        print(f"{prefix}{exc}", file=sys.stderr)
        sys.exit(1)

    from sase.bead.attribution import acting_agent_name

    try:
        publish_plan_archive_links(
            archived_path=archived_path,
            draft_path=plan_path,
            original_text=original,
            link_inlet=link_inlet,
            target_tier=target_tier,
            artifacts_dir=artifacts_dir,
            authored_validation=validation,
            created_by=acting_agent_name() or os.environ.get("USER") or "unknown",
        )
    except PlanArchiveError as exc:
        prefix = "" if exc.already_prefixed else "Error: "
        print(f"{prefix}{exc}", file=sys.stderr)
        sys.exit(1)

    try:
        _write_staged_handoff(
            _build_plan_staged_record(
                plan_file=str(archived_path),
                original_file=str(plan_path),
                extra_payload=plan_extras or None,
            ),
            artifacts_dir=artifacts_dir,
            command="sase plan propose",
            reservation_id=reservation_id,
        )
    except _StagedHandoffError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)

    # Forwarding is recorded only after the plan's human-facing handoff is
    # durable. An auto-approved plan stays in the lineage chain and resolves
    # when that chain finishes instead.
    if not auto_applies and plan_decision.forward_incident_id:
        from sase.agent.escalation_stage import forward_escalation_incident

        forward_escalation_incident(
            plan_decision.forward_incident_id,
            category=plan_decision.forward_category,
        )

    # Pulse a file at a path the TUI inotify watcher and surface-token probe
    # both see. The marker write deeper in the artifact tree does not reliably
    # wake Agents-tab refreshes, especially for sharded ace-run layouts.
    _touch_turn_refresh_pulse_for_artifacts_dir(artifacts_dir)

    print(
        "Staged plan proposal. Nothing starts until this turn ends; "
        "finish with `/sase_final`."
    )
    sys.exit(0)
