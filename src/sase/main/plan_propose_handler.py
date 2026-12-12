"""Handler for ``sase plan propose <plan_file>``."""

from __future__ import annotations

import json
import os
import sys
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, cast

from sase.agent.pending_handoff_write import PendingHandoffError, handoff_guard

if TYPE_CHECKING:
    from sase.sdd.plan_validate import PlanValidationResult

# Longest source line echoed in a formatted-plan error (keeps `tail` readable).
_SOURCE_LINE_LIMIT = 160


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


def _validate_plan_text(
    text: str, target_tier: str, artifacts_dir: str
) -> PlanValidationResult:
    """Validate plan *text* in authoring mode, including decision host checks.

    A failing host check (or an exception from it) comes back as a failed
    result carrying the extra diagnostics, with no validated plan.
    """
    from sase.sdd.plan_validate import PlanValidationResult, validate_plan

    validation = validate_plan(text, target_tier)
    if validation.plan is None or not getattr(
        validation.plan, "decisions", cast(Any, ())
    ):
        return validation

    from sase.sdd.plan_decisions import validate_host_checks

    try:
        extra = validate_host_checks(
            text,
            validation,
            artifacts_dir,
            strict_quotes=True,
        )
    except Exception as exc:
        from sase.sdd.plan_validate import PlanDiagnostic, PlanDiagnosticSeverity

        extra = [
            PlanDiagnostic(
                severity=PlanDiagnosticSeverity.ERROR,
                code="decision-host-check-failed",
                field_path="decisions",
                message=f"plan decision host checks failed: {exc}",
                line=None,
            )
        ]
    if not extra:
        return validation
    return PlanValidationResult(
        schema_version=validation.schema_version,
        ok=False,
        diagnostics=(*validation.diagnostics, *extra),
        plan=None,
    )


_CalloutSignature = tuple[str, str | None, str]


def _callout_signature(validation: PlanValidationResult) -> list[_CalloutSignature]:
    """The ordered ``(id, key, branch)`` of each callout; lines are ignored."""
    callouts = getattr(validation.plan, "decision_callouts", cast(Any, ()))
    return [(c.id, c.key, c.branch) for c in callouts]


def _callout_label(signature: _CalloutSignature) -> str:
    """Render a callout as it is authored: ``id = key`` or ``id = yes|no``."""
    callout_id, key, branch = signature
    return f"{callout_id} = {key or branch}"


def _formatted_plan_failure(
    authored: PlanValidationResult,
    formatted: str,
    target_tier: str,
    artifacts_dir: str,
) -> str | None:
    """Describe how formatting broke an already-valid plan, or ``None``.

    Prettier may reshape the text the agent validated, and the host validates
    the archived copy only after the runner is gone.  This returns a short
    message (agents pipe propose into ``tail``) when the formatted text fails
    validation or its decision callouts differ from the authored ones.
    """
    result = _validate_plan_text(formatted, target_tier, artifacts_dir)
    lines: list[str] = []
    source_lines = formatted.splitlines()
    for diagnostic in result.diagnostics:
        if not diagnostic.is_error:
            continue
        if diagnostic.line is None:
            lines.append(f"formatted [{diagnostic.code}] {diagnostic.message}")
            continue
        lines.append(
            f"formatted line {diagnostic.line} [{diagnostic.code}] {diagnostic.message}"
        )
        if 0 < diagnostic.line <= len(source_lines):
            text = source_lines[diagnostic.line - 1].strip()
            if len(text) > _SOURCE_LINE_LIMIT:
                text = text[: _SOURCE_LINE_LIMIT - 1] + "…"
            lines.append(f"    {text}")
    if result.plan is not None:
        before = _callout_signature(authored)
        after = _callout_signature(result)
        if before != after:
            lost = Counter(before) - Counter(after)
            gained = Counter(after) - Counter(before)
            lines.extend(f"lost callout: {_callout_label(c)}" for c in lost.elements())
            lines.extend(
                f"unexpected callout: {_callout_label(c)}" for c in gained.elements()
            )
            if not lost and not gained:
                lines.append("callouts were reordered")
    if result.ok and not lines:
        return None
    return "\n".join(
        [
            "Error: formatting this plan for the archive would change its "
            "meaning; nothing was proposed.",
            *lines,
            "Give each > [!decision] header its own paragraph or rephrase the "
            "affected text, then rerun sase plan propose.",
        ]
    )


class PlanArchiveError(Exception):
    """A plan draft could not be archived for its approval gate.

    ``already_prefixed`` marks messages that already carry their own
    ``Error:`` headline (formatted-plan failures), so callers print them
    bare; all other messages print with an ``Error:`` prefix.
    """

    def __init__(self, message: str, *, already_prefixed: bool = False) -> None:
        super().__init__(message)
        self.already_prefixed = already_prefixed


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
    active_bead = phase_bead or epic_bead or agent_bead
    return {
        "phase_bead": phase_bead,
        "epic_bead": epic_bead,
        "parent_plan": parent_plan,
        "agent_bead": agent_bead,
        "active_bead": active_bead,
    }


def _archive_plan_draft(
    *,
    draft_path: Path,
    content_text: str,
    restore_text: str,
    target_tier: str,
    artifacts_dir: str,
    authored_validation: PlanValidationResult,
    phase_bead: str = "",
    epic_bead: str = "",
    parent_plan: str = "",
    agent_bead: str = "",
) -> Path:
    """Format, stamp, and archive a validated plan draft for its gate.

    Archives *content_text* (usually the artifact-link inlet stripped out),
    consumes the scratch *draft_path*, and returns the archived path. Raises
    :class:`PlanArchiveError` with a human-readable message when any step
    fails; the scratch file is restored from *restore_text* whenever the
    archive is dropped.
    """
    from sase.file_references import format_with_prettier

    active_bead = phase_bead or epic_bead or agent_bead
    stamps: dict[str, str] = {}
    from sase.bead.attribution import acting_agent_name
    from sase.agent.identity import resolve_turn_model_label

    if proposed_by := acting_agent_name():
        stamps["proposed_by"] = proposed_by
    if proposed_with := resolve_turn_model_label(artifacts_dir):
        stamps["proposed_with"] = proposed_with
    from sase.sdd.plan_project import plan_project_for_artifacts_dir

    if project := plan_project_for_artifacts_dir(artifacts_dir):
        stamps["project"] = project
    if target_tier == "tale" and active_bead:
        stamps["bead"] = active_bead
    elif target_tier == "epic" and active_bead:
        # Preserve an explicit parent selected by the author. Automatic
        # parenting is only a convenience for an otherwise unparented epic.
        if not getattr(authored_validation.plan, "parent_bead", None):
            try:
                from sase.workflows.commit.bead_hooks import bead_status_fact

                active_bead_status = bead_status_fact(active_bead, os.getcwd())
            except Exception:  # noqa: BLE001 - an unreadable status keeps legacy stamping.
                active_bead_status = "unreadable"
            if active_bead_status == "closed":
                print(
                    f"Active bead `{active_bead}` is already closed; proposing a "
                    "top-level epic (the PARENT plan section still links the earlier plan)."
                )
            else:
                stamps["parent_bead"] = active_bead

    # Format plan file in-place with prettier before archiving.  Stamp the
    # managed association first so the archived copy is fully formatted.
    raw = content_text
    if stamps:
        from sase.sdd.frontmatter import set_frontmatter_fields

        raw = set_frontmatter_fields(raw, stamps)
    if parent_plan:
        from sase.sdd.plan_header_writes import upsert_parent_plan_section

        raw = upsert_parent_plan_section(raw, parent_plan)
    if "bead" in stamps:
        from sase.sdd.plan_header_writes import refresh_bead_plan_section

        raw = refresh_bead_plan_section(raw)
    formatted = format_with_prettier(raw)

    # The formatted text is what gets archived, and the host validates the
    # archived copy only after this runner is gone.  Check it here, while the
    # agent can still fix the plan: nothing below this point has run yet, so
    # a failure leaves the scratch file, the archive, and the runner untouched.
    # Archival formats the plan a second time; a first pass that only
    # normalizes emphasis can make the second pass invalid, so check that
    # text too.
    if failure := _formatted_plan_failure(
        authored_validation, formatted, target_tier, artifacts_dir
    ):
        raise PlanArchiveError(failure, already_prefixed=True)
    if failure := _formatted_plan_failure(
        authored_validation,
        format_with_prettier(formatted),
        target_tier,
        artifacts_dir,
    ):
        raise PlanArchiveError(failure, already_prefixed=True)
    if formatted != restore_text:
        draft_path.write_text(formatted, encoding="utf-8")

    # Move plan into the ~/.sase/plans/ archive, consuming the scratch file.
    from sase.llm_provider._plan_utils import move_plan_to_sase

    archived_path = move_plan_to_sase(str(draft_path))
    return archived_path


def _publish_plan_archive_links(
    *,
    archived_path: Path,
    draft_path: Path,
    original_text: str,
    link_inlet: Any,
    target_tier: str,
    artifacts_dir: str,
    authored_validation: PlanValidationResult,
    created_by: str,
) -> None:
    """Publish artifact-link inlet blocks onto an archived plan.

    Raises :class:`PlanArchiveError` (restoring the scratch file and dropping
    the archive) when the inlet or the final archived bytes are invalid.
    """
    from sase.core.paths import sase_subdir
    from sase.sdd.artifact_link_inlet import (
        ArtifactLinkFrontmatterInletError,
        publish_plan_artifact_link_inlet,
    )
    from sase.sdd.plan_refs import canonicalize_plan_reference_from_roots

    if link_inlet.entries:
        source_ref = canonicalize_plan_reference_from_roots(
            archived_path,
            roots=(sase_subdir("plans"),),
        )
        if source_ref is None:
            draft_path.write_text(original_text, encoding="utf-8")
            archived_path.unlink(missing_ok=True)
            raise PlanArchiveError(
                f"archived plan has no canonical plan reference: {archived_path}"
            )
        try:
            publish_plan_artifact_link_inlet(
                archived_path,
                source_ref=source_ref,
                inlet=link_inlet,
            )
        except ArtifactLinkFrontmatterInletError as exc:
            draft_path.write_text(original_text, encoding="utf-8")
            archived_path.unlink(missing_ok=True)
            raise PlanArchiveError(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - any inlet failure keeps the scratch plan.
            draft_path.write_text(original_text, encoding="utf-8")
            archived_path.unlink(missing_ok=True)
            raise PlanArchiveError(str(exc)) from exc

    _derive_links_for_archived_plan(
        archived_path,
        created_by=created_by,
        artifacts_dir=artifacts_dir,
    )

    # Publishing the link inlet rewrites the archived copy's managed link
    # blocks, so validate the bytes the host will actually see.  Only the
    # scratch file is consumed by now: put it back as the agent wrote it and
    # drop the archive so the agent can fix the plan and propose again.
    if link_inlet.entries and (
        failure := _formatted_plan_failure(
            authored_validation,
            archived_path.read_text(encoding="utf-8"),
            target_tier,
            artifacts_dir,
        )
    ):
        draft_path.write_text(original_text, encoding="utf-8")
        archived_path.unlink(missing_ok=True)
        raise PlanArchiveError(failure, already_prefixed=True)


def archive_fallback_plan_draft(
    *,
    origin: str,
    draft_path: str,
    tier: str,
    bead_association: dict[str, str],
) -> Path:
    """Archive a carried draft at escalation-fallback time.

    The archive step runs here — not at stage time — because an escalated
    draft was never formatted, stamped, or moved when it converted to a
    pipe. The draft is re-validated, so changed bytes fail here loudly.
    Raises :class:`PlanArchiveError` when the draft is unreadable, invalid,
    or cannot be archived; the scratch file is restored on archive failure.
    """
    from sase.sdd.artifact_link_inlet import (
        ArtifactLinkFrontmatterInletError,
        parse_plan_artifact_link_inlet,
        validate_plan_artifact_link_inlet,
    )

    path = Path(draft_path)
    try:
        original = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError) as exc:
        raise PlanArchiveError(f"fallback draft is unreadable: {exc}") from exc
    try:
        link_inlet = parse_plan_artifact_link_inlet(original)
        validate_plan_artifact_link_inlet(link_inlet)
    except ArtifactLinkFrontmatterInletError as exc:
        raise PlanArchiveError(f"fallback draft inlet is invalid: {exc}") from exc
    validation = _validate_plan_text(original, tier, origin)
    if not validation.ok:
        raise PlanArchiveError("fallback draft is no longer valid")
    archived = _archive_plan_draft(
        draft_path=path,
        content_text=link_inlet.content_without_inlet,
        restore_text=original,
        target_tier=tier,
        artifacts_dir=origin,
        authored_validation=validation,
        phase_bead=bead_association.get("phase_bead", ""),
        epic_bead=bead_association.get("epic_bead", ""),
        parent_plan=bead_association.get("parent_plan", ""),
        agent_bead=bead_association.get("agent_bead", ""),
    )

    from sase.bead.attribution import acting_agent_name

    _publish_plan_archive_links(
        archived_path=archived,
        draft_path=path,
        original_text=original,
        link_inlet=link_inlet,
        target_tier=tier,
        artifacts_dir=origin,
        authored_validation=validation,
        created_by=acting_agent_name() or os.environ.get("USER") or "unknown",
    )
    return archived


def handle_plan_propose_command(
    plan_file: str,
    *,
    forward_category: str | None = None,
) -> NoReturn:
    """Submit a plan file for approval (used by /sase_plan skill).

    Admission and reservation happen before any plan archive or artifact-link
    mutation; the validated proposal is staged for host adoption.
    """
    try:
        artifacts_dir = handoff_guard(command="sase plan propose")
    except PendingHandoffError as exc:
        print(f"Error: {exc}", file=sys.stderr)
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
    from sase.main.plan_validate_render import render_validation_human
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
    validation = _validate_plan_text(original, target_tier, artifacts_dir)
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
        archived_path = _archive_plan_draft(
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
        _publish_plan_archive_links(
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


def _derive_links_for_archived_plan(
    archived_path: Path, *, created_by: str, artifacts_dir: str
) -> None:
    """Best-effort: derive candidate links (e.g. `implements` from `bead:`).

    Proposal-time link publication stays beside archiving so the archived
    plan and its links keep their existing host-owned sidecar commit path.
    Never raises: a derivation failure must not block a plan handoff.
    """

    try:
        from sase.artifact_links.derive import DerivableDocument
        from sase.sdd.artifact_link_derivation import derive_and_persist_artifact_links
        from sase.sdd.artifact_link_store import resolve_artifact_link_store
        from sase.sdd.plan_refs import canonicalize_plan_reference_from_roots

        link_store = resolve_artifact_link_store()
        plans_root = link_store.sidecar_roots.get("plan")
        ref = (
            None
            if plans_root is None
            else canonicalize_plan_reference_from_roots(
                archived_path, roots=(plans_root,)
            )
        )
        if ref is not None:
            derive_and_persist_artifact_links(
                link_store,
                (DerivableDocument(ref=ref, path=archived_path),),
                created_by=created_by,
                artifacts_dir=artifacts_dir,
            )
    except Exception:
        pass
