"""Prompt-bar candidate building for the ``+`` VCS project/PR completion menu.

This is the thin TUI bridge between the headless catalog in
:mod:`sase.macro.vcs_project_completion` and the prompt input bar's
:class:`~sase.ace.tui.widgets.file_completion.CompletionCandidate` machinery.

The accept path applies the core target-position binding
(:func:`sase.project_tags.apply_project_tag_selection`), so a candidate's
``insertion`` is the row's verbatim text: ``+<name> `` for project rows (or
``#<workflow>:<name> `` when the name is not in the tag grammar) and
``#<workflow>:<patch> `` for PR rows.
"""

from __future__ import annotations

from sase.ace.tui.widgets.file_completion import CompletionCandidate
from sase.macro.vcs_project_completion import (
    VcsProjectEntry,
    filter_vcs_project_entries,
    peek_vcs_project_completion_entries,
)

VCS_PROJECT_COMPLETION_KIND = "vcs_project"
"""``_completion_kind`` value identifying the ``+`` project/PR menu."""

_NO_ACTIVE_PROJECTS_LABEL = "no enabled projects or PRs"
"""Placeholder row text shown when the project/PR catalog is empty."""

_LOADING_LABEL = "loading projects..."
"""Placeholder row text shown until the first catalog build finishes."""


def build_no_active_projects_placeholder() -> CompletionCandidate:
    """Return the single dim placeholder row for an empty project/PR catalog.

    The placeholder carries ``metadata=None`` so the accept path recognizes it
    as non-selectable (accepting it is a no-op dismiss) and the renderer styles
    it dim.
    """
    return _placeholder(_NO_ACTIVE_PROJECTS_LABEL)


def build_loading_projects_placeholder() -> CompletionCandidate:
    """Return the dim, non-selectable row for a catalog that is still loading."""
    return _placeholder(_LOADING_LABEL)


def _placeholder(label: str) -> CompletionCandidate:
    return CompletionCandidate(
        display=label,
        insertion="",
        is_dir=False,
        name="",
        metadata=None,
    )


def _candidate(entry: VcsProjectEntry) -> CompletionCandidate:
    """Build one completion candidate from a project/PR *entry*.

    Project rows insert the ``+<name>`` tag (or the ``#<workflow>:<name>``
    ref when the name is not in the tag grammar); PR rows insert their
    ``#<workflow>:<patch>`` ref. The trailing space is the row's own
    separator for the core target-position accept.
    """
    if entry.kind == "project" and entry.tag:
        insertion = f"{entry.tag} "
    else:
        insertion = f"{entry.display_tag} "
    return CompletionCandidate(
        display=entry.name,
        insertion=insertion,
        is_dir=False,
        name=entry.name,
        metadata=entry,
    )


def vcs_project_completion_candidates(
    query: str,
    *,
    entries: list[VcsProjectEntry] | None = None,
) -> tuple[list[CompletionCandidate], bool]:
    """Return ``(candidates, catalog_is_empty)`` for *query*.

    ``catalog_is_empty`` is ``True`` only when there are *zero* project or PR
    entries, so the caller shows a placeholder row rather than dismissing the
    menu. When the catalog is non-empty but *query* filters everything out,
    ``candidates`` is empty and ``catalog_is_empty`` is ``False`` (the caller
    dismisses).

    This runs on every keystroke, so it only filters the last snapshot in
    memory. Opening the menu refreshes that snapshot in a worker.

    Args:
        query: The filter text after the ``+`` (empty matches all entries).
        entries: Catalog to filter; the last built snapshot when omitted.
    """
    source = entries if entries is not None else peek_vcs_project_completion_entries()
    if not source:
        return [], True
    return [_candidate(entry) for entry in filter_vcs_project_entries(source, query)], (
        False
    )


__all__ = [
    "VCS_PROJECT_COMPLETION_KIND",
    "build_loading_projects_placeholder",
    "build_no_active_projects_placeholder",
    "vcs_project_completion_candidates",
]
