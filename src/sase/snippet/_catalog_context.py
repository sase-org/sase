"""Project identity and workspace resolution for snippet catalog loads."""

from __future__ import annotations

from pathlib import Path

from sase.macro._glossary_catalog_projects import select_project
from sase.macro.glossary_catalog import enabled_project_records
from sase.snippet.models import SnippetCatalogContext


def resolve_snipstop_project_dir(context: SnippetCatalogContext) -> Path | None:
    """Return opt-in *workspace_dir* when a SASE project declares ``.snipstop.yml``."""
    workspace = context.workspace_dir
    if workspace is None:
        return None
    if not (workspace / ".snipstop.yml").is_file():
        return None
    is_sase_project = (
        context.key is not None
        or (workspace / ".sase").is_dir()
        or (workspace / "sase" / "sase.yml").is_file()
    )
    return workspace if is_sase_project else None


def resolve_snippet_catalog_context(
    project_ref: str | None,
    *,
    launch_workspace: str | Path | None = None,
) -> SnippetCatalogContext:
    """Resolve project identity for a catalog load without changing CWD."""
    selected = select_project(
        project_ref,
        enabled_project_records(None),
        launch_workspace=launch_workspace,
    )
    if selected is not None:
        return SnippetCatalogContext(
            key=selected.key,
            name=selected.name,
            aliases=selected.aliases,
            workspace_dir=selected.workspace_dir,
        )
    # An unknown directory cannot opt a parent project into the catalog.
    # Registered workspaces were resolved above. Otherwise only inspect
    # the supplied root (or the current directory) for SASE markers.
    fallback_root = None
    if launch_workspace is not None:
        fallback_root = Path(launch_workspace).expanduser()
    elif project_ref is None:
        try:
            fallback_root = Path.cwd()
        except OSError:
            pass
    return SnippetCatalogContext(
        key=None,
        name=project_ref,
        aliases=(),
        workspace_dir=fallback_root,
    )
