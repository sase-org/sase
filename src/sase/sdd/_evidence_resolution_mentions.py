"""Locate artifact references and project prefixes inside evidence text."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sase.artifact_ref_operations import parse_artifact_ref
from sase.project_display_names import ProjectRefDisplaySnapshot
from sase.sdd._evidence_resolution_types import EvidenceProject


def prefixed_project(
    projects: Mapping[str, EvidenceProject],
    display: ProjectRefDisplaySnapshot,
    item: str,
    span: list[int] | None,
    default: EvidenceProject,
) -> EvidenceProject:
    """Return the enabled project named just before ``span``, else ``default``."""
    if span is None:
        return default
    prefix = item[: span[0]].rstrip()
    if not prefix:
        return default
    matches: list[tuple[int, EvidenceProject]] = []
    for candidate in projects.values():
        if not candidate.enabled:
            continue
        aliases = tuple(
            alias for alias, key in display.aliases.items() if key == candidate.key
        )
        for label_or_alias in (candidate.label, *aliases):
            ref = label_or_alias.strip()
            if ref and prefix.casefold().endswith(ref.casefold()):
                start = len(prefix) - len(ref)
                if start == 0 or prefix[start - 1].isspace():
                    matches.append((len(ref), candidate))
    if not matches:
        return default
    longest = max(length for length, _candidate in matches)
    winners = {
        candidate.key: candidate for length, candidate in matches if length == longest
    }
    return next(iter(winners.values())) if len(winners) == 1 else default


def plain_reference(
    projects: Mapping[str, EvidenceProject],
    display: ProjectRefDisplaySnapshot,
    item: str,
) -> tuple[Any, list[int]] | None:
    """Parse a whole raw ref or a project-prefixed raw ref through Rust."""
    start = len(item) - len(item.lstrip())
    end = len(item.rstrip())
    if end <= start:
        return None
    raw = item[start:end]
    try:
        return parse_artifact_ref(raw), [start, end]
    except Exception:
        pass

    content = item[start:]
    prefix_matches: list[tuple[int, EvidenceProject, str]] = []
    for candidate in projects.values():
        if not candidate.enabled:
            continue
        aliases = tuple(
            alias for alias, key in display.aliases.items() if key == candidate.key
        )
        for label_or_alias in (candidate.label, *aliases):
            prefix = label_or_alias.strip()
            if not prefix:
                continue
            folded_prefix = prefix.casefold() + " "
            if content[: len(folded_prefix)].casefold() != folded_prefix:
                continue
            prefix_matches.append((len(prefix), candidate, prefix))
    if not prefix_matches:
        return None
    longest = max(length for length, _candidate, _prefix in prefix_matches)
    winners = [
        (candidate, prefix)
        for length, candidate, prefix in prefix_matches
        if length == longest
    ]
    if len({candidate.key for candidate, _prefix in winners}) != 1:
        return None
    selected, prefix = winners[0]
    ref_start = start + len(prefix) + 1
    ref_end = len(item.rstrip())
    try:
        return parse_artifact_ref(item[ref_start:ref_end]), [ref_start, ref_end]
    except Exception:
        return None


def byte_span_to_characters(text: str, start: int, end: int) -> list[int] | None:
    """Convert a UTF-8 byte span to character offsets, or ``None`` if invalid."""
    encoded = text.encode("utf-8")
    if start < 0 or end < start or end > len(encoded):
        return None
    try:
        return [
            len(encoded[:start].decode("utf-8")),
            len(encoded[:end].decode("utf-8")),
        ]
    except UnicodeDecodeError:
        return None


__all__ = ["byte_span_to_characters", "plain_reference", "prefixed_project"]
