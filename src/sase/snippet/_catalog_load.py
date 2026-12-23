"""Load Snipstop and macro snippet sources into one project's catalog."""

from __future__ import annotations

from collections.abc import Mapping
import os
from pathlib import Path

from sase.core.snippet_catalog_facade import (
    SnipstopCatalogResult,
    load_snipstop_catalog,
    resolve_snipstop_config_path,
)
from sase.macro import loader as macro_loader
from sase.macro.snippet_bridge import build_macro_snippet_entries_from_catalog
from sase.snippet._catalog_build import build_snippet_catalog
from sase.snippet._catalog_context import (
    resolve_snippet_catalog_context,
    resolve_snipstop_project_dir,
)
from sase.snippet._catalog_paths import short_display_path
from sase.snippet.models import (
    SnippetCatalog,
    SnippetLayerDiagnostic,
    SnippetSourceContribution,
    SnippetSourceKind,
)


def load_snippet_catalog(
    project_ref: str | None = None,
    *,
    launch_workspace: str | Path | None = None,
    pending_saves: Mapping[str, str] | None = None,
    config_path: str | Path | None = None,
) -> SnippetCatalog:
    """Load one project's provenance-aware snippet catalog via ``snipstop-core``."""
    context = resolve_snippet_catalog_context(
        project_ref, launch_workspace=launch_workspace
    )
    macro_project = context.name or project_ref
    macro_entries = build_macro_snippet_entries_from_catalog(
        macro_loader.get_all_macros(project=macro_project),
        include_shadowed=True,
    )
    snipstop_project_dir = resolve_snipstop_project_dir(context)
    snipstop_result, layer_diagnostics, layer_stack = _load_snipstop_layer(
        config_path=config_path,
        project_dir=snipstop_project_dir,
    )
    config_contributions = (
        _snipstop_contributions(snipstop_result) if snipstop_result is not None else ()
    )
    return build_snippet_catalog(
        context,
        macro_entries=macro_entries,
        config_contributions=config_contributions,
        pending_saves=pending_saves,
        layer_diagnostics=layer_diagnostics,
        layer_paths=tuple(path for _name, path in layer_stack),
        layer_names=tuple(name for name, _path in layer_stack),
        snipstop=snipstop_result,
    )


def _load_snipstop_layer(
    *,
    config_path: str | Path | None,
    project_dir: Path | None,
) -> tuple[
    SnipstopCatalogResult | None,
    tuple[SnippetLayerDiagnostic, ...],
    tuple[tuple[str, str | None], ...],
]:
    try:
        result = load_snipstop_catalog(
            config_path=config_path,
            project_dir=project_dir,
        )
    except Exception as exc:
        resolved_path = (
            str(config_path)
            if config_path is not None
            else resolve_snipstop_config_path(None).path
        )
        return (
            None,
            (
                SnippetLayerDiagnostic(
                    message=str(exc),
                    path=resolved_path,
                    layer="snipstop",
                ),
            ),
            (("snipstop", resolved_path),),
        )

    layers: list[tuple[str, str | None]] = [("snipstop", result.config_path)]
    if result.project_overlay_path is not None:
        layers.append(("project_snipstop", result.project_overlay_path))
    return result, (), tuple(layers)


def _snipstop_contributions(
    snipstop: SnipstopCatalogResult,
) -> tuple[SnippetSourceContribution, ...]:
    contributions: list[SnippetSourceContribution] = []
    for entry in snipstop.entries:
        source_path = entry.source_path or snipstop.config_path
        is_project = entry.origin == "project_global" or (
            snipstop.project_overlay_path is not None
            and source_path == snipstop.project_overlay_path
        )
        kind: SnippetSourceKind = "project" if is_project else "user"
        contributions.append(
            SnippetSourceContribution(
                trigger=entry.trigger,
                template=entry.raw_template,
                kind=kind,
                path=source_path,
                display_path=short_display_path(source_path),
                writable=_is_writable(source_path),
                description=entry.description,
                layer=entry.origin,
                scope=entry.scope,
                match_mode=entry.match_mode,
                capitalize=entry.capitalize,
                direct_tab=entry.direct_tab,
            )
        )
    return tuple(contributions)


def _is_writable(path: str | None) -> bool:
    if not path:
        return False
    candidate = Path(path)
    if candidate.exists():
        return candidate.is_file() and os.access(candidate, os.W_OK)
    ancestor = candidate.parent
    while not ancestor.exists() and ancestor.parent != ancestor:
        ancestor = ancestor.parent
    return ancestor.exists() and os.access(ancestor, os.W_OK)
