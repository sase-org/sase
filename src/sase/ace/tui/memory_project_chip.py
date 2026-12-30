"""Memory ownership labels for the Agents, Memory and Statistics views."""

from __future__ import annotations

from rich.text import Text

from sase.project_display_names import (
    ProjectDisplaySnapshot,
    cached_project_display_snapshot,
    project_display_snapshot_is_warm,
)


def memory_project_chip(
    key: str,
    kind: str | None = None,
    *,
    snapshot: ProjectDisplaySnapshot | None = None,
) -> Text:
    """Render a project name in its catalog accent without loading any records."""
    if kind in {"linked", "external"}:
        mark = "▣" if kind == "linked" else "◆"
        return Text(
            f"{mark} {key}",
            style="bold #FFAFD7" if kind == "linked" else "bold #FFD787",
        )

    # Startup loads this module, but only a chip needs the tag package.
    from sase.project_tags.catalog import peek_project_tag_catalog

    catalog = peek_project_tag_catalog()
    if snapshot is None and project_display_snapshot_is_warm():
        snapshot = cached_project_display_snapshot()
    label = snapshot.get(key) if snapshot is not None else None
    accent = None
    if catalog is not None:
        for target in catalog.targets:
            if target.key == key:
                label = label or target.name
                accent = target.accent
                break
    if not label:
        # A cold catalog or a deleted project must not expose a provider key.
        label = "unknown" if key.startswith("gh_") and "__" in key else key
    return Text.assemble(
        ("+", f"dim {accent}" if accent else "dim"),
        (label, f"bold {accent}" if accent else "bold"),
    )
