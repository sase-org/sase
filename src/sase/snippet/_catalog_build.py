"""Compose already-loaded snippet contributions into a provenance catalog."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path

from sase.core.snippet_catalog_facade import (
    ComposedSnippetCatalog,
    SnippetCall,
    SnippetDiagnostic,
    SnippetTriggerValidation,
    SnipstopCatalogEntry,
    SnipstopCatalogResult,
    compose_snippet_catalog,
    snipstop_content_digest,
    validate_snippet_trigger_for_mode,
)
from sase.macro.snippet_bridge import MacroSnippetEntry
from sase.snippet.models import (
    SnippetCatalog,
    SnippetCatalogContext,
    SnippetEntry,
    SnippetLayerDiagnostic,
    SnippetRelations,
    SnippetSourceContribution,
    is_macro_derived_kind,
)


def empty_snippet_catalog() -> SnippetCatalog:
    """Return an empty provenance catalog for tests and name-step defaults."""
    return build_snippet_catalog(
        SnippetCatalogContext(key=None, name=None, aliases=(), workspace_dir=None),
        macro_entries=(),
        config_contributions=(),
    )


def build_snippet_catalog(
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
