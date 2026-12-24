"""Dangling and unpublished artifact reference checks."""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Any

from sase.artifact_cli._link_health_constants import RESOLVED_STATUSES
from sase.artifact_cli._link_health_foreign_beads import ForeignBeads
from sase.artifact_cli.references import resolve_cli_reference
from sase.artifact_refs import ArtifactRefContext
from sase.sdd._artifact_link_store_support import kind_of_ref
from sase.sdd.artifact_link_store import ArtifactLinkStore


def dangling_refs(
    rows: list[dict[str, Any]],
    store: ArtifactLinkStore,
    *,
    context: ArtifactRefContext,
    resolve_reference: Callable[..., Any] = resolve_cli_reference,
    kinds: Collection[str] | None = None,
) -> tuple[list[str], list[str]]:
    seen: set[str] = set()
    dangling: list[str] = []
    unpublished_agents: list[str] = []
    bead_ids = known_bead_ids(store) if kinds is None or "bead" in kinds else None
    foreign_beads = ForeignBeads(store)
    foreign_bead_ids: list[str] = []
    for row in rows:
        for key in ("source_ref", "target_ref"):
            ref = str(row.get(key) or "")
            if not ref or ref in seen:
                continue
            seen.add(ref)
            if kinds is not None and kind_of_ref(ref) not in kinds:
                continue
            if ref.startswith("bead:"):
                bead_id = ref.removeprefix("bead:")
                if bead_ids is not None and bead_id in bead_ids:
                    continue
                if foreign_beads.owns(bead_id):
                    foreign_bead_ids.append(bead_id)
                    continue
                if bead_ids is not None:
                    dangling.append(ref)
                    continue
            try:
                result = resolve_reference(ref, context=context)
            except (RuntimeError, ValueError):
                if kind_of_ref(ref) == "agent":
                    unpublished_agents.append(ref)
                else:
                    dangling.append(ref)
                continue
            if result.resolution.status not in RESOLVED_STATUSES:
                if kind_of_ref(ref) == "agent":
                    unpublished_agents.append(ref)
                else:
                    dangling.append(ref)
    if foreign_bead_ids:
        missing = foreign_beads.missing(foreign_bead_ids)
        dangling.extend(f"bead:{bead_id}" for bead_id in missing)
    return sorted(dangling), sorted(unpublished_agents)


def known_bead_ids(store: ArtifactLinkStore) -> set[str] | None:
    if store.beads_dir is None:
        return None
    try:
        from sase.bead.store_locator import open_bead_project_for_beads_dir

        with open_bead_project_for_beads_dir(store.beads_dir) as project:
            return {str(issue.id) for issue in project.list_issues()}
    except Exception:  # noqa: BLE001 - fall back to regular artifact resolution
        return None


__all__ = [
    "dangling_refs",
    "known_bead_ids",
]
