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


def _rewrite_binding() -> Any:
    from sase.core.rust import require_rust_binding

    return require_rust_binding("project_tag_rewrite_clusters")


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


def rewrite_project_tag_clusters_with_catalog(text: str, catalog: Any) -> str:
    """Rewrite launchable clusters using a loaded project catalog."""
    if "+" not in text:
        return text
    rewrite = _rewrite_binding()(text, catalog.wire_targets())
    return str(rewrite["text"])


def rewrite_project_tag_clusters_for_launch(text: str) -> str:
    """Rewrite resolved prompt-start clusters before launch planning."""
    if not find_project_tag_clusters(text):
        return text
    from sase.project_tags.catalog import ensure_project_tag_catalog

    return rewrite_project_tag_clusters_with_catalog(text, ensure_project_tag_catalog())


def reject_inline_macro_project_tag_clusters(
    text: str,
    *,
    extra_macros: dict[str, Any] | None = None,
) -> None:
    """Expand *text*'s inline macros and reject the project tags they bring in."""
    if "#" not in text:
        return
    from sase.macro.processor import (
        LAUNCH_DEFERRED_MACRO_NAMES,
        process_macro_references,
        prompt_may_reference_macro,
    )

    if not prompt_may_reference_macro(text, extra_macros):
        return

    from sase.macro.read_only import active_read_only_expansion, read_only_expansion

    if active_read_only_expansion() is None:
        with read_only_expansion():
            expanded = process_macro_references(
                text,
                extra_macros=extra_macros,
                defer_macro_names=LAUNCH_DEFERRED_MACRO_NAMES,
                raise_on_error=True,
            )
    else:
        expanded = process_macro_references(
            text,
            extra_macros=extra_macros,
            defer_macro_names=LAUNCH_DEFERRED_MACRO_NAMES,
            raise_on_error=True,
        )
    reject_project_tag_clusters_after_macro_expansion(expanded)


def reject_project_tag_clusters_after_macro_expansion(text: str) -> None:
    """Raise if an inline macro put project tags where a target goes.

    *text* is a prompt after launch-time macro expansion. Its own target is
    already a ``#`` ref by then, the default ``#git:home`` included, so a macro's
    tags come too late to pick the project. Text that only mentions a project,
    such as prose or a diff with a ``+import`` line, is fine.
    """
    if "+" not in text:
        return
    clusters = find_project_tag_clusters(text)
    tags = (
        tuple(member.tag for member in clusters[0].members)
        if clusters
        else _late_project_tags(text)
    )
    if not tags:
        return

    from sase.project_tags.tags import ProjectTagError

    one = len(tags) == 1
    raise ProjectTagError(
        f"An inline macro expands to project tag{'' if one else 's'} "
        f"{', '.join(f'`{tag}`' for tag in tags)}, but a macro cannot pick the "
        f"project. Put `{' '.join(tags)}` at the start of the submitted prompt "
        f"instead, or use backticks to only mention {'it' if one else 'them'}."
    )


def _late_project_tags(text: str) -> tuple[str, ...]:
    """Return the tags in *text* that try to pick a project it already has."""
    from sase.macro._parsing_vcs_targets import opening_project_tag_spans
    from sase.macro.alt_inspect import alternations
    from sase.project_tags.catalog import ensure_project_tag_catalog
    from sase.project_tags.tags import spell_out_tag_branches, workspace_target_errors

    catalog = ensure_project_tag_catalog()
    if catalog is None:
        return ()
    text = spell_out_tag_branches(text)
    errors = workspace_target_errors(text, catalog)
    if not errors:
        return ()

    # Core reports every second target. Only a tag that opens the prompt or a
    # branch was meant as one; any other tag is part of the agent's text.
    opening = opening_project_tag_spans(text, catalog)
    groups = alternations(text)
    late: list[tuple[int, int]] = []
    for error in errors:
        start, end = int(str(error["start"])), int(str(error["end"]))
        picked = [span for span in opening if start <= span[0] < end]
        if error["code"] == "target_inside_and_outside_group":
            # The error covers the target outside the group.
            picked = [
                span
                for span in opening
                if any(group.start <= span[0] < group.end for group in groups)
            ] or picked
        late += picked
    return tuple(dict.fromkeys(text[start:end] for start, end in sorted(late)))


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
    "reject_inline_macro_project_tag_clusters",
    "reject_project_tag_clusters_after_macro_expansion",
    "rewrite_project_tag_clusters_for_launch",
    "rewrite_project_tag_clusters_with_catalog",
]
