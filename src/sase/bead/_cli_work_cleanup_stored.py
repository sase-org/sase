"""List the dismissed copies that go when bead work takes over a name.

A dismissed agent leaves a stored copy behind, also of runs whose directories
are long gone. Reusing a name removes every copy under it, so the preview has to
know them: a cleanup never removes what it did not list.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sase.bead.cli_work_cleanup_types import CleanupTarget


def with_stored_copies(
    targets: Iterable[CleanupTarget],
    owners: Mapping[str, dict[str, object] | None],
) -> tuple[CleanupTarget, ...]:
    """Add to each replaced name the stored copies that it still has.

    *owners* are the registry entries by name. They lead to the copies behind a
    session or clan of which nothing else is left.
    """
    from sase.ace.dismissed_agents import dismissed_bundles_dir

    listed = tuple(targets)
    replaced = [target for target in listed if target.destructive]
    root = dismissed_bundles_dir()
    if not replaced or not root.is_dir():
        return listed
    released: dict[str, dict[str, str]] = {
        target.name: dict(_entry_copies(owners.get(target.name)))
        for target in replaced
        if target.action == "RELEASE"
    }
    names = {target.name for target in replaced}
    names.update(name for copies in released.values() for name in copies.values())
    by_name = _copies_by_name(root, names)
    seen: set[str] = set()
    result: list[CleanupTarget] = []
    for target in listed:
        if target.destructive and target.name not in seen:
            seen.add(target.name)
            own = released.get(target.name, {})
            copies = {*own, *by_name.get(target.name, ())}
            for name in own.values():
                copies.update(by_name.get(name, ()))
            target = _with_copies(target, copies - {target.bundle_path})
        result.append(target)
    return tuple(result)


def _with_copies(target: CleanupTarget, copies: set[str]) -> CleanupTarget:
    if not copies:
        return target
    noun = "copy" if len(copies) == 1 else "copies"
    return replace(
        target,
        stored_copies=tuple(sorted(copies)),
        detail=f"{target.detail} (and {len(copies)} dismissed {noun})",
    )


def _entry_copies(entry: Mapping[str, object] | None) -> Iterator[tuple[str, str]]:
    """Return the stored copies behind a registry entry, with their agent names."""
    from sase.ace.dismissed_bundle_index import read_bundle

    if entry is None:
        return
    others = entry.get("collision_owners")
    for owner in (entry, *(others if isinstance(others, list) else ())):
        path = owner.get("bundle_path") if isinstance(owner, Mapping) else None
        if not isinstance(path, str) or not path:
            continue
        try:
            name = read_bundle(Path(path)).get("agent_name")
        except (OSError, ValueError):
            name = None
        yield path, name if isinstance(name, str) else ""


def _copies_by_name(root: Path, names: set[str]) -> dict[str, list[str]]:
    from sase.ace.dismissed_agents import rebuild_dismissed_bundle_index
    from sase.ace.dismissed_bundle_index import query_summaries

    def query() -> list[Any] | None:
        # Copies of agents that were revived since still lie there too.
        return query_summaries(root, agent_names=names - {""}, visibility=None)

    summaries = query()
    if summaries is None:
        rebuild_dismissed_bundle_index()
        summaries = query() or []
    found: dict[str, list[str]] = {}
    for summary in summaries:
        found.setdefault(str(summary.agent_name), []).append(str(summary.bundle_path))
    return found


__all__ = ["with_stored_copies"]
