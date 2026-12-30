"""Derive ``derives-from`` rows from plan ``research:`` frontmatter."""

from __future__ import annotations

from sase.artifact_links.derive._model import DerivableDocument, DerivedLinkCandidate
from sase.sdd.plan_research import plan_research_entries
from sase.sdd.plan_tiers import parse_plan_frontmatter

# Link IDs are built from this text, so a plain-string entry must keep it.
_DEFAULT_DESCRIPTION = "derived from the plan's `research:` frontmatter field"
# Core's limit for a link reason. An archived plan may hold a longer one.
_MAX_DESCRIPTION_CHARS = 240


def derive_plan_research(
    document: DerivableDocument,
) -> tuple[DerivedLinkCandidate, ...]:
    """Emit canonical artifact lineage for resolvable plan research refs.

    Repo-relative paths and external URLs remain human-readable plan metadata;
    only canonical artifact refs become link rows. An entry's ``why`` becomes
    the link's description. Explicit ``links:`` entries
    with the same ``derives-from`` target own their authored description and
    are not duplicated here.
    """
    kind, _, _ = document.ref.partition(":")
    if kind != "plan":
        return ()
    try:
        content = document.read_text()
    except (OSError, UnicodeError):
        return ()
    frontmatter, error = parse_plan_frontmatter(content)
    if error is not None:
        return ()

    research = plan_research_entries(frontmatter)
    if not research:
        return ()

    from sase.sdd.artifact_link_store import canonicalize_artifact_link_ref

    explicit_targets: set[str] = set()
    raw_links = frontmatter.get("links")
    if isinstance(raw_links, list):
        for entry in raw_links:
            if not isinstance(entry, dict) or entry.get("relation") != "derives-from":
                continue
            raw_target = entry.get("ref")
            if isinstance(raw_target, str):
                try:
                    explicit_targets.add(canonicalize_artifact_link_ref(raw_target))
                except (RuntimeError, TypeError, ValueError):
                    continue

    candidates: list[DerivedLinkCandidate] = []
    seen: set[str] = set()
    for value, why in research:
        if value.startswith(("http://", "https://")) or ":" not in value:
            continue
        try:
            canonical_ref = canonicalize_artifact_link_ref(value)
        except (RuntimeError, TypeError, ValueError):
            continue
        if canonical_ref in seen or canonical_ref in explicit_targets:
            continue
        seen.add(canonical_ref)
        candidates.append(
            DerivedLinkCandidate(
                source_ref=document.ref,
                relation="derives-from",
                target_ref=canonical_ref,
                description=(
                    why
                    if why is not None and len(why) <= _MAX_DESCRIPTION_CHARS
                    else _DEFAULT_DESCRIPTION
                ),
            )
        )
    return tuple(candidates)


__all__ = ["derive_plan_research"]
