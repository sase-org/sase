"""Shared value types for batch evidence resolution."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class EvidenceProject:
    """One known project as seen by a single evidence batch."""

    key: str
    label: str
    workspace: Path | None
    enabled: bool


def evidence_item(
    index: int,
    item: str,
    *,
    status: str,
    span: list[int] | None = None,
    ref: str | None = None,
    kind: str | None = None,
    target: str = "none",
    project: EvidenceProject | None = None,
    url: str | None = None,
    pinned: bool = False,
    revision: str | None = None,
    reason: str | None = None,
) -> dict[str, object]:
    """Build one result row in the evidence resolve wire shape."""
    return {
        "index": index,
        "input": item,
        "span": span,
        "ref": ref,
        "kind": kind,
        "target": target,
        "project": None if project is None else project.key,
        "project_label": None if project is None else project.label,
        "url": url,
        "pinned": pinned,
        "revision": revision,
        "status": status,
        "reason": reason,
    }


__all__ = ["EvidenceProject", "evidence_item"]
