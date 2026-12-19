"""Project-aware snippet catalog loader backed by Rust ``snipstop-core``.

Resolves a project workspace without changing process CWD, loads the Snipstop
user catalog (plus opt-in project ``.snipstop.yml`` overlays), merges read-only
``macro`` ``snippet:`` projections beneath Snipstop, and preserves exact Rust
Snipstop semantics for suffix triggers, scope, capitalization, and Capture
eligibility.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
import os
from pathlib import Path

from sase.core.snippet_catalog_facade import (
    ComposedSnippetCatalog,
    SnippetCall,
    SnippetDiagnostic,
    SnippetTriggerValidation,
    SnipstopCatalogEntry,
    SnipstopCatalogResult,
    compose_snippet_catalog,
    load_snipstop_catalog,
    resolve_snipstop_config_path,
    snipstop_content_digest,
    validate_snippet_trigger_for_mode,
)
from sase.macro import loader as macro_loader
from sase.macro._glossary_catalog_projects import select_project
from sase.macro.glossary_catalog import enabled_project_records
from sase.macro.snippet_bridge import (
    MacroSnippetEntry,
    build_macro_snippet_entries_from_catalog,
)
from sase.snippet.models import (
    SnippetCatalog,
    SnippetCatalogContext,
    SnippetEntry,
    SnippetLayerDiagnostic,
    SnippetRelations,
    SnippetSourceContribution,
    SnippetSourceKind,
    is_macro_derived_kind,
)


def _short_display_path(path: str | None) -> str | None:
    if not path:
        return None
    home = str(Path.home())
    if path.startswith(home + "/"):
        return "~" + path[len(home) :]
    return path


def empty_snippet_catalog() -> SnippetCatalog:
    """Return an empty provenance catalog for tests and name-step defaults."""
    return _build_snippet_catalog(
        SnippetCatalogContext(key=None, name=None, aliases=(), workspace_dir=None),
        macro_entries=(),
        config_contributions=(),
    )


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
    return _build_snippet_catalog(
        context,
        macro_entries=macro_entries,
        config_contributions=config_contributions,
        pending_saves=pending_saves,
        layer_diagnostics=layer_diagnostics,
        layer_paths=tuple(path for _name, path in layer_stack),
        layer_names=tuple(name for name, _path in layer_stack),
        snipstop=snipstop_result,
    )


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
                display_path=_short_display_path(source_path),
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


def _build_snippet_catalog(
    context: SnippetCatalogContext,
    *,
    macro_entries: Sequence[MacroSnippetEntry],
    config_contributions: Sequence[SnippetSourceContribution],
    pending_saves: Mapping[str, str] | None = None,
    layer_diagnostics: Sequence[SnippetLayerDiagnostic] = (),
    layer_paths: Sequence[str | None] = (),
    layer_names: Sequence[str] = (),
    snipstop: SnipstopCatalogResult | None = None,
) -> SnippetCatalog:
    """Compose explicit templates from already-loaded source contributions."""
    by_trigger: dict[str, list[SnippetSourceContribution]] = {}
    explicit: dict[str, str] = {}
    for entry in macro_entries:
        _record_contribution(
            by_trigger,
            explicit,
            _macro_contribution(entry),
            overlay=False,
        )
    effective_config: dict[str, str] = {}
    for contribution in config_contributions:
        _record_contribution(by_trigger, explicit, contribution, overlay=True)
        if contribution.trigger in explicit:
            effective_config[contribution.trigger] = contribution.template
    if pending_saves:
        for trigger, template in pending_saves.items():
            _record_contribution(
                by_trigger,
                explicit,
                SnippetSourceContribution(
                    trigger=trigger,
                    template=template,
                    kind="pending",
                    path=None,
                    display_path="pending",
                    writable=False,
                ),
                overlay=True,
            )

    snipstop_by_trigger: dict[str, SnipstopCatalogEntry] = (
        {entry.trigger: entry for entry in snipstop.entries}
        if snipstop is not None
        else {}
    )
    if snipstop is not None and not macro_entries and not pending_saves:
        return _catalog_from_pure_snipstop(
            context=context,
            by_trigger=by_trigger,
            explicit=explicit,
            effective_config=effective_config,
            layer_diagnostics=layer_diagnostics,
            layer_paths=layer_paths,
            layer_names=layer_names,
            snipstop=snipstop,
            snipstop_by_trigger=snipstop_by_trigger,
        )

    composed = _compose_hybrid_catalog(
        explicit=explicit,
        by_trigger=by_trigger,
        snipstop=snipstop,
        snipstop_by_trigger=snipstop_by_trigger,
    )
    aliases_for: dict[str, list[str]] = {trigger: [] for trigger in explicit}
    for alias, source in composed.alias_provenance.items():
        aliases_for.setdefault(source, []).append(alias)

    rust_by_trigger: dict[str, list[SnippetDiagnostic]] = {
        trigger: [] for trigger in explicit
    }
    for diagnostic in composed.diagnostics:
        rust_by_trigger.setdefault(diagnostic.trigger, []).append(diagnostic)

    entries = tuple(
        _make_entry(
            trigger=trigger,
            raw_template=explicit[trigger],
            composed_template=composed.templates.get(trigger, explicit[trigger]),
            origin=_winning_contribution(by_trigger[trigger]),
            aliases=tuple(aliases_for.get(trigger, ())),
            contributions=tuple(by_trigger[trigger]),
            outbound=composed.outbound.get(trigger, ()),
            inbound=composed.inbound.get(trigger, ()),
            calls=composed.calls.get(trigger, ()),
            diagnostics=tuple(rust_by_trigger.get(trigger, ())),
            snipstop_entry=snipstop_by_trigger.get(trigger),
            snipstop=snipstop,
        )
        for trigger in sorted(explicit)
    )
    return SnippetCatalog(
        context=context,
        entries=entries,
        composed=composed,
        layer_diagnostics=tuple(layer_diagnostics),
        explicit_templates=dict(explicit),
        effective_config_templates=dict(effective_config),
        layer_paths=tuple(layer_paths),
        layer_names=tuple(layer_names),
        config_path=None if snipstop is None else snipstop.config_path,
        config_exists=False if snipstop is None else snipstop.config_exists,
        project_overlay_path=(
            None if snipstop is None else snipstop.project_overlay_path
        ),
        revision_digest="" if snipstop is None else snipstop.revision_digest,
        config_digest="" if snipstop is None else snipstop.config_digest,
        project_overlay_digest=(
            None if snipstop is None else snipstop.project_overlay_digest
        ),
        settings=None if snipstop is None else snipstop.settings,
    )


def _catalog_from_pure_snipstop(
    *,
    context: SnippetCatalogContext,
    by_trigger: dict[str, list[SnippetSourceContribution]],
    explicit: dict[str, str],
    effective_config: dict[str, str],
    layer_diagnostics: Sequence[SnippetLayerDiagnostic],
    layer_paths: Sequence[str | None],
    layer_names: Sequence[str],
    snipstop: SnipstopCatalogResult,
    snipstop_by_trigger: Mapping[str, SnipstopCatalogEntry],
) -> SnippetCatalog:
    triggers_map: dict[str, SnippetTriggerValidation] = {
        trigger: validate_snippet_trigger_for_mode(
            trigger, snipstop_by_trigger[trigger].match_mode
        )
        for trigger in explicit
    }
    calls_map: dict[str, tuple[SnippetCall, ...]] = {
        trigger: snipstop_by_trigger[trigger].calls for trigger in explicit
    }
    outbound_map: dict[str, tuple[str, ...]] = {
        trigger: snipstop_by_trigger[trigger].outbound for trigger in explicit
    }
    inbound_map: dict[str, tuple[str, ...]] = {
        trigger: snipstop_by_trigger[trigger].inbound for trigger in explicit
    }
    # Rust reports invalid triggers as diagnostics but still includes them
    # in the composed map. Never expose a spelling without a catalog entry.
    aliases = {
        alias: source
        for alias, source in snipstop.alias_provenance.items()
        if source in explicit
    }
    composed = ComposedSnippetCatalog(
        templates={
            name: body
            for name, body in snipstop.composed_templates.items()
            if name in explicit or name in aliases
        },
        alias_provenance=aliases,
        triggers=triggers_map,
        calls=calls_map,
        outbound=outbound_map,
        inbound=inbound_map,
        diagnostics=snipstop.diagnostics,
    )
    diags_by_trigger: dict[str, list[SnippetDiagnostic]] = {
        trigger: [] for trigger in explicit
    }
    for diag in snipstop.diagnostics:
        diags_by_trigger.setdefault(diag.trigger, []).append(diag)

    entries = tuple(
        _make_entry(
            trigger=trigger,
            raw_template=snipstop_by_trigger[trigger].raw_template,
            composed_template=snipstop_by_trigger[trigger].composed_template,
            origin=_winning_contribution(by_trigger[trigger]),
            aliases=snipstop_by_trigger[trigger].aliases,
            contributions=tuple(by_trigger[trigger]),
            outbound=snipstop_by_trigger[trigger].outbound,
            inbound=snipstop_by_trigger[trigger].inbound,
            calls=snipstop_by_trigger[trigger].calls,
            diagnostics=tuple(diags_by_trigger.get(trigger, ())),
            snipstop_entry=snipstop_by_trigger[trigger],
            snipstop=snipstop,
        )
        for trigger in sorted(explicit)
    )
    return SnippetCatalog(
        context=context,
        entries=entries,
        composed=composed,
        layer_diagnostics=tuple(layer_diagnostics),
        explicit_templates=dict(explicit),
        effective_config_templates=dict(effective_config),
        layer_paths=tuple(layer_paths),
        layer_names=tuple(layer_names),
        config_path=snipstop.config_path,
        config_exists=snipstop.config_exists,
        project_overlay_path=snipstop.project_overlay_path,
        revision_digest=snipstop.revision_digest,
        config_digest=snipstop.config_digest,
        project_overlay_digest=snipstop.project_overlay_digest,
        settings=snipstop.settings,
    )


def _compose_hybrid_catalog(
    *,
    explicit: Mapping[str, str],
    by_trigger: Mapping[str, Sequence[SnippetSourceContribution]],
    snipstop: SnipstopCatalogResult | None,
    snipstop_by_trigger: Mapping[str, SnipstopCatalogEntry],
) -> ComposedSnippetCatalog:
    composed = compose_snippet_catalog(explicit)
    templates = dict(composed.templates)
    alias_provenance = dict(composed.alias_provenance)
    triggers = dict(composed.triggers)
    mode_by_trigger = {
        trigger: _winning_contribution(contribs).match_mode
        for trigger, contribs in by_trigger.items()
    }
    diagnostics: list[SnippetDiagnostic] = []
    for diag in composed.diagnostics:
        mode = mode_by_trigger.get(diag.trigger, "word")
        if (
            diag.code == "invalid_trigger"
            and validate_snippet_trigger_for_mode(diag.trigger, mode).valid
        ):
            continue
        diagnostics.append(diag)

    # The compatibility composer accepts only a template map. Keep the
    # scope checks, unguarded-variable notes, and alias policy from the
    # full Snipstop catalog.
    if snipstop is not None:
        diagnostics.extend(
            diag
            for diag in snipstop.diagnostics
            if diag.code in ("scope_violation", "unguarded_variable")
            and diag not in diagnostics
        )
    for trigger, mode in mode_by_trigger.items():
        triggers[trigger] = validate_snippet_trigger_for_mode(trigger, mode)
    for alias, source in list(alias_provenance.items()):
        meta = snipstop_by_trigger.get(source)
        if meta is not None:
            allowed = alias in meta.aliases
        else:
            allowed = snipstop is None or snipstop.settings.capitalize_aliases
        if not allowed:
            del alias_provenance[alias]
            if alias not in explicit:
                templates.pop(alias, None)

    return ComposedSnippetCatalog(
        templates=templates,
        alias_provenance=alias_provenance,
        triggers=triggers,
        calls=composed.calls,
        outbound=composed.outbound,
        inbound=composed.inbound,
        diagnostics=tuple(diagnostics),
    )


def _make_entry(
    *,
    trigger: str,
    raw_template: str,
    composed_template: str,
    origin: SnippetSourceContribution,
    aliases: tuple[str, ...],
    contributions: tuple[SnippetSourceContribution, ...],
    outbound: tuple[str, ...],
    inbound: tuple[str, ...],
    calls: tuple[SnippetCall, ...],
    diagnostics: tuple[SnippetDiagnostic, ...],
    snipstop_entry: SnipstopCatalogEntry | None,
    snipstop: SnipstopCatalogResult | None,
) -> SnippetEntry:
    source_digest = _entry_source_digest(origin.path, snipstop)
    if is_macro_derived_kind(origin.kind):
        return SnippetEntry(
            trigger=trigger,
            raw_template=raw_template,
            composed_template=composed_template,
            origin=origin,
            aliases=aliases,
            contributions=contributions,
            relations=SnippetRelations(outbound=outbound, inbound=inbound, calls=calls),
            diagnostics=diagnostics,
            scope="sase",
            match_mode="word",
            capture_eligible=False,
            capture_field_count=0,
            capture_omission_reason="scoped",
            source_digest=source_digest,
        )
    if snipstop_entry is not None and origin.kind != "pending":
        return SnippetEntry(
            trigger=trigger,
            raw_template=raw_template,
            composed_template=composed_template,
            origin=origin,
            aliases=aliases,
            contributions=contributions,
            relations=SnippetRelations(outbound=outbound, inbound=inbound, calls=calls),
            diagnostics=diagnostics,
            scope=snipstop_entry.scope,
            match_mode=snipstop_entry.match_mode,
            capitalize=snipstop_entry.capitalize,
            direct_tab=snipstop_entry.direct_tab,
            required_vars=snipstop_entry.required_vars,
            capture_eligible=snipstop_entry.capture_eligible,
            capture_field_count=snipstop_entry.capture_field_count,
            capture_omission_reason=snipstop_entry.capture_omission_reason,
            source_digest=source_digest,
        )
    return SnippetEntry(
        trigger=trigger,
        raw_template=raw_template,
        composed_template=composed_template,
        origin=origin,
        aliases=aliases,
        contributions=contributions,
        relations=SnippetRelations(outbound=outbound, inbound=inbound, calls=calls),
        diagnostics=diagnostics,
        scope=origin.scope,
        match_mode=origin.match_mode,
        capitalize=origin.capitalize,
        direct_tab=origin.direct_tab,
        capture_eligible=origin.scope == "global" and "\n" not in composed_template,
        capture_field_count=0,
        capture_omission_reason=(
            "multiline"
            if "\n" in composed_template
            else ("scoped" if origin.scope != "global" else None)
        ),
        source_digest=source_digest,
    )


def _entry_source_digest(
    source_path: str | None,
    snipstop: SnipstopCatalogResult | None,
) -> str:
    if snipstop is not None:
        if (
            snipstop.project_overlay_path is not None
            and source_path == snipstop.project_overlay_path
            and snipstop.project_overlay_digest is not None
        ):
            return snipstop.project_overlay_digest
        if source_path == snipstop.config_path:
            return snipstop.config_digest
    if source_path:
        candidate = Path(source_path)
        if candidate.is_file():
            try:
                return snipstop_content_digest(candidate.read_bytes())
            except OSError:
                return ""
    return ""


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


def _macro_contribution(entry: MacroSnippetEntry) -> SnippetSourceContribution:
    return SnippetSourceContribution(
        trigger=entry.trigger,
        template=entry.template,
        kind="macro",
        path=entry.source_path_display,
        display_path=entry.source_path_display,
        writable=False,
        macro_name=entry.macro_name,
        description=entry.description,
        scope="sase",
        match_mode="word",
    )


def _record_contribution(
    store: dict[str, list[SnippetSourceContribution]],
    explicit: dict[str, str],
    contribution: SnippetSourceContribution,
    *,
    overlay: bool,
) -> None:
    if not validate_snippet_trigger_for_mode(
        contribution.trigger, contribution.match_mode
    ).valid:
        return
    existing = store.setdefault(contribution.trigger, [])
    winner_id = contribution.path or contribution.kind
    if overlay:
        store[contribution.trigger] = [
            item
            if item.shadowed_by is not None
            else replace(item, shadowed_by=winner_id)
            for item in existing
        ]
        store[contribution.trigger].append(contribution)
        explicit[contribution.trigger] = contribution.template
        return
    if existing:
        current_id = existing[0].path or existing[0].kind
        existing.append(replace(contribution, shadowed_by=current_id))
        return
    existing.append(contribution)
    explicit[contribution.trigger] = contribution.template


def _winning_contribution(
    contributions: Sequence[SnippetSourceContribution],
) -> SnippetSourceContribution:
    for item in reversed(contributions):
        if item.shadowed_by is None:
            return item
    return contributions[-1]


def _helper_source(kind: SnippetSourceKind) -> str:
    if is_macro_derived_kind(kind):
        return "macro"
    return "snipstop"


def _helper_display_path(origin: SnippetSourceContribution) -> str | None:
    if is_macro_derived_kind(origin.kind):
        return origin.display_path
    return origin.display_path or _short_display_path(origin.path)


__all__ = [
    "editor_helper_entries",
    "empty_snippet_catalog",
    "load_snippet_catalog",
    "prompt_catalog_projection",
    "resolve_snippet_catalog_context",
    "resolve_snipstop_project_dir",
]
