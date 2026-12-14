"""Project tag clusters: side-by-side tags that run a prompt once per project.

A cluster is a run of two or more ``+<project>`` tags at the start of a prompt
segment, such as ``+bob-cli +sase do x``. Plain tag expansion leaves clusters as
typed, so code that asks which project a prompt names must come through here
instead of expanding the tags and looking for a ``#`` ref.

``sase_core`` owns the cluster rule; this module only adapts its wire records.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sase.project_tags.catalog import ProjectTagCatalog, ProjectTagTarget


@dataclass(frozen=True)
class ProjectTagClusterMember:
    """One tag of a cluster, with code-point offsets into the scanned text."""

    start: int
    end: int
    name: str
    """The name as typed, without the ``+``."""
    target: ProjectTagTarget | None = None
    """The project, or ``None`` when it is unresolved or no catalog was given."""
    ref: str | None = None
    """The ``#<workflow>:<key>`` ref the tag stands for, when it can launch."""

    @property
    def tag(self) -> str:
        """The tag spelled with the project's name, else as typed."""
        if self.target is not None and self.target.tag is not None:
            return self.target.tag
        return f"+{self.name}"


@dataclass(frozen=True)
class ProjectTagCluster:
    """Two or more side-by-side tags, in typed order."""

    start: int
    end: int
    segment_start: int
    members: tuple[ProjectTagClusterMember, ...]

    @property
    def refs(self) -> tuple[str, ...]:
        """The distinct refs of the members that can launch, in typed order."""
        return tuple(
            dict.fromkeys(
                member.ref for member in self.members if member.ref is not None
            )
        )


def _clusters_binding() -> Any:
    from sase.core.rust import require_rust_binding

    return require_rust_binding("project_tag_clusters")


def find_project_tag_clusters(
    text: str,
    catalog: ProjectTagCatalog | None = None,
) -> tuple[ProjectTagCluster, ...]:
    """Return the cluster at the start of each ``---`` segment of *text*.

    Finding a cluster never needs *catalog*; it only fills in each member's
    ``target`` and ``ref``. Keystroke and render paths pass the warm snapshot
    from :func:`~sase.project_tags.catalog.peek_project_tag_catalog`.
    """
    if text.count("+") < 2:
        return ()
    scan = _clusters_binding()
    records = scan(text, None)
    if records and catalog is not None:
        records = scan(text, catalog.wire_targets())
    return tuple(
        ProjectTagCluster(
            start=int(record["start"]),
            end=int(record["end"]),
            segment_start=int(record["segment_start"]),
            members=tuple(_member(raw, catalog) for raw in record["members"]),
        )
        for record in records
    )


def _member(raw: Any, catalog: ProjectTagCatalog | None) -> ProjectTagClusterMember:
    resolution = raw["resolution"]
    target = None
    if (
        catalog is not None
        and resolution is not None
        and resolution["kind"] == "resolved"
    ):
        target = catalog.target(int(resolution["target_index"]))
    return ProjectTagClusterMember(
        start=int(raw["start"]),
        end=int(raw["end"]),
        name=str(raw["name"]),
        target=target,
        ref=raw["replacement"],
    )


def leading_project_tag_cluster(
    text: str,
    catalog: ProjectTagCatalog | None = None,
) -> ProjectTagCluster | None:
    """Return the cluster that opens the first segment of *text*, if any."""
    from sase.macro._parsing_vcs_tags import split_frontmatter_block

    clusters = find_project_tag_clusters(text, catalog)
    if not clusters:
        return None
    frontmatter, _body = split_frontmatter_block(text)
    return clusters[0] if clusters[0].segment_start == len(frontmatter) else None


def primary_project_tag_text(text: str) -> str:
    """Return *text* with each cluster reduced to its first tag.

    For code that wants *the* project of a prompt: the first tag wins. The
    result is for reading only, never for launching or storing.
    """
    for cluster in reversed(find_project_tag_clusters(text)):
        text = text[: cluster.members[0].end] + text[cluster.end :]
    return text


__all__ = [
    "ProjectTagCluster",
    "ProjectTagClusterMember",
    "find_project_tag_clusters",
    "leading_project_tag_cluster",
    "primary_project_tag_text",
]
