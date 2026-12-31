"""Shared text for the contributions that followers leave on a bead."""

from __future__ import annotations

from collections.abc import Iterable

from sase.bead.model import BeadContribution

CONTRIBUTIONS_SECTION_LABEL = "Contributions"


def contribution_facts_label(contribution: BeadContribution) -> str:
    """Return the run facts, for example ``failed · gpt · 2 tries``."""

    facts = [contribution.outcome.value]
    if contribution.model:
        facts.append(contribution.model)
    if contribution.tries > 1:
        facts.append(f"{contribution.tries} tries")
    if contribution.unread:
        count = len(contribution.unread)
        facts.append(f"did not read {count} change{'' if count == 1 else 's'}")
    return " · ".join(facts)


def contributions_search_text(contributions: Iterable[BeadContribution]) -> str:
    """Flatten contributions to the text that sase-core's search matches."""

    return "\n".join(
        value
        for contribution in contributions
        for value in (contribution.agent, contribution.summary, *contribution.refs)
        if value
    )


__all__ = [
    "CONTRIBUTIONS_SECTION_LABEL",
    "contribution_facts_label",
    "contributions_search_text",
]
