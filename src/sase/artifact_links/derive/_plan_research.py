"""Derive ``derives-from`` rows from plan ``research:`` frontmatter."""

from __future__ import annotations

from sase.artifact_links.derive._model import DerivableDocument, DerivedLinkCandidate
from sase.sdd.plan_tiers import parse_plan_frontmatter


def derive_plan_research(
    document: DerivableDocument,
) -> tuple[DerivedLinkCandidate, ...]:
    """Emit canonical artifact lineage for resolvable plan research refs.

    Repo-relative paths and external URLs remain human-readable plan metadata;
    only canonical artifact refs become link rows. Explicit ``links:`` entries
    with the same ``derives-from`` target own their authored description and
    are not duplicated here.
    """
    kind, _, _ = document.ref.partition(":")
    if kind != "plan":
        return ()
    try:
        content = document.path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return ()
    frontmatter, error = parse_plan_frontmatter(content)
    if error is not None:
        return ()

    raw_research = frontmatter.get("research")
    research: tuple[str, ...]
    if isinstance(raw_research, str):
        research = (raw_research,)
    elif isinstance(raw_research, list):
        research = tuple(item for item in raw_research if isinstance(item, str))
    else:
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
    for locator in research:
        value = locator.strip()
        if not value or value.startswith(("http://", "https://")) or ":" not in value:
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
                description="derived from the plan's `research:` frontmatter field",
            )
        )
    return tuple(candidates)


__all__ = ["derive_plan_research"]
