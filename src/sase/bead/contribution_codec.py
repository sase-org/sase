"""Wire decoding for the contributions that followers leave on a bead.

Mirrors ``BeadContributionWire`` in sase-core (wire key ``contributions``).
"""

from __future__ import annotations

from sase.bead.model import (
    BeadContribution,
    BeadContributionCause,
    ContributionOutcome,
)


def contributions_from_list(value: object) -> list[BeadContribution]:
    """Decode a bead's contributions, skipping entries that are unusable.

    Every caller reads persisted state, and a bead that cannot be listed at
    all is worse than one with an unreadable contribution.
    """
    if not isinstance(value, list):
        return []
    decoded = (_contribution_from_dict(item) for item in value)
    return [contribution for contribution in decoded if contribution is not None]


def _contribution_from_dict(value: object) -> BeadContribution | None:
    if not isinstance(value, dict) or not value.get("agent"):
        return None
    try:
        outcome = ContributionOutcome(str(value.get("outcome")))
    except ValueError:
        return None
    return BeadContribution(
        agent=str(value["agent"]),
        outcome=outcome,
        summary=_optional_text(value.get("summary")),
        model=_optional_text(value.get("model")),
        started_at=_optional_text(value.get("started_at")),
        finished_at=_optional_text(value.get("finished_at")),
        tries=_count(value.get("tries"), default=1),
        refs=_texts(value.get("refs")),
        more_refs=_count(value.get("more_refs"), default=0),
        unread=_texts(value.get("unread")),
        cause=_cause(value.get("cause")),
    )


def _cause(value: object) -> BeadContributionCause | None:
    if not isinstance(value, dict) or not value.get("kind"):
        return None
    return BeadContributionCause(str(value["kind"]), _optional_text(value.get("text")))


def _optional_text(value: object) -> str | None:
    return None if value is None else str(value)


def _texts(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(str(item) for item in value if item is not None)


def _count(value: object, *, default: int) -> int:
    return value if isinstance(value, int) and value >= default else default


__all__ = ["contributions_from_list"]
