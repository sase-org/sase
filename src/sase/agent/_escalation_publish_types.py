"""Shared withheld-boundary publisher types."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class PublishedBoundary:
    """Result of publishing one withheld escalation boundary."""

    kind: str
    gate_id: str
    gate_artifacts_dir: str | None = None
    archived_plan_path: str | None = None
    outcome: str | None = None
    created: bool = True


__all__ = [
    "PublishedBoundary",
]
