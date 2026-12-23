"""Project a loaded snippet catalog into its prompt and editor-helper views."""

from __future__ import annotations

from sase.snippet._catalog_paths import short_display_path
from sase.snippet.models import (
    SnippetCatalog,
    SnippetSourceContribution,
    SnippetSourceKind,
    is_macro_derived_kind,
)


def prompt_catalog_projection(
    catalog: SnippetCatalog,
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """Return ``(explicit, composed, config)`` maps for ACE prompt snapshots."""
    return (
        dict(catalog.explicit_templates),
        dict(catalog.composed_templates),
        dict(catalog.effective_config_templates),
    )


def editor_helper_entries(catalog: SnippetCatalog) -> list[dict[str, str | None]]:
    """Project the catalog into the editor-helper snippet-catalog wire."""
    metadata: dict[str, dict[str, str | None]] = {}
    for entry in catalog.entries:
        origin = entry.origin
        metadata[entry.trigger] = {
            "trigger": entry.trigger,
            "template": entry.raw_template,
            "source": _helper_source(origin.kind),
            "macro_name": origin.macro_name,
            "description": origin.description,
            "source_path_display": _helper_display_path(origin),
            "match_mode": entry.match_mode,
            "scope": None if is_macro_derived_kind(origin.kind) else entry.scope,
        }
    rows: list[dict[str, str | None]] = []
    for trigger, template in catalog.composed.templates.items():
        source = catalog.composed.alias_provenance.get(trigger, trigger)
        row = dict(metadata[source])
        row["trigger"] = trigger
        row["template"] = template
        rows.append(row)
    return rows


def _helper_source(kind: SnippetSourceKind) -> str:
    if is_macro_derived_kind(kind):
        return "macro"
    return "snipstop"


def _helper_display_path(origin: SnippetSourceContribution) -> str | None:
    if is_macro_derived_kind(origin.kind):
        return origin.display_path
    return origin.display_path or short_display_path(origin.path)
