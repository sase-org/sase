"""Derive plan links to the plan's own bead and its sponsoring task."""

from __future__ import annotations

from collections.abc import Collection, Mapping

from sase.artifact_links.derive._model import DerivableDocument, DerivedLinkCandidate
from sase.sdd.plan_tiers import normalize_plan_tier, parse_plan_frontmatter

APPROVED_TASK_DESCRIPTION = "approved plan for this task"


def plan_sponsor(frontmatter: Mapping[str, object]) -> str | None:
    """Select exactly one sponsor according to the archived tier."""
    tier = normalize_plan_tier(frontmatter.get("tier"))
    if not tier or str(frontmatter.get("status")).lower() in {"rejected", "superseded"}:
        return None
    value = frontmatter.get("bead" if tier == "tale" else "parent_bead")
    return (value.strip() or None) if isinstance(value, str) else None


def derive_plan_implements_bead(
    document: DerivableDocument,
    *,
    known_bead_ids: Collection[str],
    task_bead_ids: Collection[str] = (),
) -> tuple[DerivedLinkCandidate, ...]:
    """Only callers with approval evidence for this document supply task IDs."""
    if not document.ref.startswith("plan:"):
        return ()
    try:
        content = document.read_text()
    except (OSError, UnicodeError):
        return ()
    frontmatter, error = parse_plan_frontmatter(content)
    if error is not None:
        return ()
    candidates = []
    raw_bead_id = frontmatter.get("bead_id")
    bead_id = raw_bead_id.strip() if isinstance(raw_bead_id, str) else ""
    if bead_id and bead_id in known_bead_ids:
        candidates.append(
            DerivedLinkCandidate(
                source_ref=document.ref,
                relation="implements",
                target_ref=f"bead:{bead_id}",
                description="derived from the plan's `bead_id:` frontmatter field",
            )
        )
    sponsor = plan_sponsor(frontmatter)
    if sponsor and sponsor in task_bead_ids:
        candidates.append(
            DerivedLinkCandidate(
                source_ref=document.ref,
                relation="implements",
                target_ref=f"bead:{sponsor}",
                description=APPROVED_TASK_DESCRIPTION,
            )
        )
    return tuple(candidates)
