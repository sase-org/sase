"""Archive validated plan drafts and publish their artifact links."""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.main._plan_propose_validation import (
    formatted_plan_failure,
    validate_plan_text,
)

if TYPE_CHECKING:
    from sase.sdd.plan_validate import PlanValidationResult


class PlanArchiveError(Exception):
    """A plan draft could not be archived for its approval gate.

    ``already_prefixed`` marks messages that already carry their own
    ``Error:`` headline (formatted-plan failures), so callers print them
    bare; all other messages print with an ``Error:`` prefix.
    """

    def __init__(self, message: str, *, already_prefixed: bool = False) -> None:
        super().__init__(message)
        self.already_prefixed = already_prefixed


def archive_plan_draft(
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
    from sase.sdd.plan_tiers import is_multi_phase_tier

    if target_tier == "tale" and active_bead:
        stamps["bead"] = active_bead
    elif is_multi_phase_tier(target_tier) and active_bead:
        # Preserve an explicit parent selected by the author. Automatic
        # parenting is only a convenience for an otherwise unparented epic
        # or task-parented legend.
        if not getattr(authored_validation.plan, "parent_bead", None):
            try:
                from sase.workflows.commit.bead_hooks import bead_status_fact

                active_bead_status = bead_status_fact(active_bead, os.getcwd())
            except Exception:  # noqa: BLE001 - an unreadable status keeps legacy stamping.
                active_bead_status = "unreadable"
            if active_bead_status == "closed":
                print(
                    f"Active bead `{active_bead}` is already closed; proposing a "
                    f"top-level {target_tier} (the PARENT plan section still links the earlier plan)."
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
    if failure := formatted_plan_failure(
        authored_validation, formatted, target_tier, artifacts_dir
    ):
        raise PlanArchiveError(failure, already_prefixed=True)
    if failure := formatted_plan_failure(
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


def publish_plan_archive_links(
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
        failure := formatted_plan_failure(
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
    validation = validate_plan_text(original, tier, origin)
    if not validation.ok:
        raise PlanArchiveError("fallback draft is no longer valid")
    archived = archive_plan_draft(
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

    publish_plan_archive_links(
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
