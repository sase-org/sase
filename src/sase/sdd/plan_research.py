"""Read a plan's ``research:`` frontmatter without validating it.

``sase-core`` owns the rules for this field. This reader is for text that core
has already accepted or that no longer needs to pass: archived plans, and plans
under review. It skips what it can't read instead of raising.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import NamedTuple


class PlanResearchEntry(NamedTuple):
    """One report a plan names, and what the plan takes from it.

    ``why`` is ``None`` for a plain-string entry, which carries no reason.
    """

    ref: str
    why: str | None


def plan_research_entries(
    frontmatter: Mapping[str, object] | None,
) -> tuple[PlanResearchEntry, ...]:
    """Return the ``research:`` entries of raw *frontmatter* in author order.

    Accepts one string, a list of strings, a list of ``{ref, why}`` mappings,
    or a mix of the two list forms. Never raises.
    """
    if not isinstance(frontmatter, Mapping):
        return ()
    value = frontmatter.get("research")
    items = value if isinstance(value, (list, tuple)) else (value,)
    entries: list[PlanResearchEntry] = []
    for item in items:
        # Only a list may hold mappings, as in core.
        if isinstance(item, Mapping) and item is not value:
            ref, why = _one_line(item.get("ref")), _one_line(item.get("why"))
        else:
            ref, why = _one_line(item), None
        if ref is not None:
            entries.append(PlanResearchEntry(ref, why))
    return tuple(entries)


def _one_line(value: object) -> str | None:
    """Return *value* as one stripped line, or ``None`` when it has no text."""
    if not isinstance(value, str):
        return None
    return " ".join(value.split()) or None


__all__ = ["PlanResearchEntry", "plan_research_entries"]
