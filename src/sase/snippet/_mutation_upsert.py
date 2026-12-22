"""Add or replace one snippet in Snipstop YAML after Rust validation."""

from __future__ import annotations

from pathlib import Path

from sase.core.snippet_catalog_facade import (
    SnippetMatchMode,
    SnippetTriggerValidation,
    apply_snipstop_upsert,
    compose_snippet_catalog,
    plan_snipstop_delete,
    plan_snipstop_upsert,
    validate_snippet_trigger_for_mode,
)
from sase.snippet._mutation_shared import (
    SnippetMutationError,
    SnippetReadOnlyError,
    SnippetValidationError,
    WritableSnippetScope,
    invalidate_after_write,
    normalize_target_arg,
    resolve_mutation_target,
    restore_command,
)
from sase.snippet.catalog import (
    load_snippet_catalog,
    resolve_snippet_catalog_context,
    resolve_snipstop_project_dir,
)
from sase.snippet.lookup import SnippetLookupError
from sase.snippet.models import (
    SnippetCatalog,
    SnippetCatalogContext,
    SnippetEntry,
    SnippetMutationAction,
    SnippetMutationOutcome,
    is_macro_derived_kind,
)
from sase.snippet.scope import infer_default_snippet_scope


def add_snippet(
    project_ref: str | None,
    trigger: str,
    template: str,
    *,
    scope: WritableSnippetScope | None = None,
    match_mode: SnippetMatchMode = "word",
    capitalize: bool | None = None,
    description: str | None = None,
    direct_tab: bool | None = None,
    target: str | None = None,
    force: bool = False,
    dry_run: bool = False,
    expected_digest: str | None = None,
) -> SnippetMutationOutcome:
    """Insert or replace *trigger* in Snipstop YAML after Rust validation."""
    return _upsert_snippet(
        project_ref,
        trigger,
        template,
        scope=scope,
        match_mode=match_mode,
        capitalize=capitalize,
        description=description,
        direct_tab=direct_tab,
        target=target,
        force=force,
        dry_run=dry_run,
        expected_digest=expected_digest,
        require_existing=False,
    )


def update_snippet(
    project_ref: str | None,
    trigger: str,
    template: str,
    *,
    scope: WritableSnippetScope | None = None,
    match_mode: SnippetMatchMode = "word",
    capitalize: bool | None = None,
    description: str | None = None,
    direct_tab: bool | None = None,
    target: str | None = None,
    dry_run: bool = False,
    expected_digest: str | None = None,
) -> SnippetMutationOutcome:
    """Replace an existing destination snippet after Rust validation."""
    return _upsert_snippet(
        project_ref,
        trigger,
        template,
        scope=scope,
        match_mode=match_mode,
        capitalize=capitalize,
        description=description,
        direct_tab=direct_tab,
        target=target,
        force=True,
        dry_run=dry_run,
        expected_digest=expected_digest,
        require_existing=True,
    )


def _upsert_snippet(
    project_ref: str | None,
    trigger: str,
    template: str,
    *,
    scope: WritableSnippetScope | None,
    match_mode: SnippetMatchMode,
    capitalize: bool | None,
    description: str | None,
    direct_tab: bool | None,
    target: str | None,
    force: bool,
    dry_run: bool,
    expected_digest: str | None,
    require_existing: bool,
) -> SnippetMutationOutcome:
    cleaned_trigger = _require_trigger(trigger, match_mode=match_mode)
    cleaned_template = _require_template(template)
    context = resolve_snippet_catalog_context(project_ref)
    target_override = normalize_target_arg(target)
    save_target = resolve_mutation_target(target_override)
    catalog_cfg = None if target_override is None else save_target.read_path
    catalog = load_snippet_catalog(project_ref, config_path=catalog_cfg)
    overlay_dir = resolve_snipstop_project_dir(context)
    overlay_path: Path | None = overlay_dir / ".snipstop.yml" if overlay_dir else None
    if save_target.read_path == overlay_path:
        overlay_path = None

    existing_entry = catalog.entry_for(cleaned_trigger)
    if require_existing and existing_entry is None:
        raise SnippetLookupError(cleaned_trigger)
    effective_scope = _resolve_effective_scope(
        requested_scope=scope,
        template=cleaned_template,
        trigger=cleaned_trigger,
        catalog=catalog,
        existing_entry=existing_entry,
        require_existing=require_existing,
    )
    if not force:
        _refuse_collision(catalog, cleaned_trigger, str(save_target.read_path))

    return _apply_upsert(
        catalog=catalog,
        context=context,
        config_path=save_target.read_path,
        project_overlay_path=overlay_path,
        trigger=cleaned_trigger,
        template=cleaned_template,
        scope=effective_scope,
        match_mode=match_mode,
        capitalize=capitalize,
        description=description,
        direct_tab=direct_tab,
        source_kind=save_target.source,
        force=force,
        dry_run=dry_run,
        expected_digest=expected_digest,
        require_existing=require_existing,
    )


def _apply_upsert(
    *,
    catalog: SnippetCatalog,
    context: SnippetCatalogContext,
    config_path: Path,
    project_overlay_path: Path | None,
    trigger: str,
    template: str,
    scope: WritableSnippetScope,
    match_mode: SnippetMatchMode,
    capitalize: bool | None,
    description: str | None,
    direct_tab: bool | None,
    source_kind: str,
    force: bool,
    dry_run: bool,
    expected_digest: str | None,
    require_existing: bool,
) -> SnippetMutationOutcome:
    existing_in_dest = _entry_exists_in_config(config_path, trigger, scope=scope)
    if require_existing and not existing_in_dest:
        existing_entry = catalog.entry_for(trigger)
        if existing_entry is not None and is_macro_derived_kind(
            existing_entry.origin.kind
        ):
            raise SnippetReadOnlyError(
                f"cannot update {trigger}: definition comes from "
                f"{existing_entry.origin.display_path or existing_entry.origin.kind}"
            )
        raise SnippetLookupError(trigger)

    try:
        plan = plan_snipstop_upsert(
            config_path=config_path,
            trigger=trigger,
            body=template,
            scope=scope,
            match_mode=match_mode,
            project_overlay_path=project_overlay_path,
            capitalize=capitalize,
            description=description,
            direct_tab=direct_tab,
            force=force,
            expected_digest=expected_digest,
        )
    except Exception as exc:
        raise SnippetMutationError(str(exc)) from exc

    errors = tuple(
        item
        for item in plan.diagnostics
        if item.code
        in {"direct_cycle", "indirect_cycle", "scope_violation", "invalid_trigger"}
    )
    if errors:
        raise SnippetValidationError(errors)

    action = _upsert_action(catalog, trigger, destination_has=existing_in_dest)
    digest = plan.after_digest if not dry_run else plan.before_digest
    source_saved = not dry_run
    chezmoi_applied = False
    apply_error: str | None = None
    if not dry_run:
        result = apply_snipstop_upsert(
            config_path=config_path,
            trigger=trigger,
            body=template,
            scope=scope,
            match_mode=match_mode,
            project_overlay_path=project_overlay_path,
            capitalize=capitalize,
            description=description,
            direct_tab=direct_tab,
            force=force,
            expected_digest=plan.before_digest
            if expected_digest is None
            else expected_digest,
            raise_on_conflict=True,
        )
        source_saved = result.source_saved
        chezmoi_applied = result.chezmoi_applied
        apply_error = result.apply_error
        if result.written_digest is not None:
            digest = result.written_digest
        invalidate_after_write(plan.write_path, plan.read_path)

    project_name = context.name or ""
    return SnippetMutationOutcome(
        project_name=project_name,
        trigger=trigger,
        template=template,
        action=action,
        read_path=plan.read_path,
        write_path=plan.write_path,
        apply_target=plan.apply_target,
        source_kind=source_kind,
        via_chezmoi=plan.via_chezmoi,
        restore_command=restore_command(
            trigger,
            template,
            project_name,
            plan.read_path,
            scope=scope,
            force=action in {"replaced", "shadowed"},
        ),
        affected_backlinks=plan.inbound_callers,
        revealed=None,
        removed_paths=(),
        dry_run=dry_run,
        content_digest=digest,
        created=not existing_in_dest,
        scope=scope,
        match_mode=match_mode,
        source_saved=source_saved,
        chezmoi_applied=chezmoi_applied,
        apply_error=apply_error,
        unified_diff=plan.unified_diff,
    )


def _entry_exists_in_config(
    config_path: Path,
    trigger: str,
    *,
    scope: WritableSnippetScope,
) -> bool:
    if not config_path.is_file():
        return False
    try:
        plan_snipstop_delete(
            config_path=config_path,
            trigger=trigger,
            scope=scope,
            force=True,
        )
    except Exception as exc:
        if "not found in" in str(exc):
            return False
        raise
    return True


def _resolve_effective_scope(
    *,
    requested_scope: WritableSnippetScope | None,
    template: str,
    trigger: str,
    catalog: SnippetCatalog,
    existing_entry: SnippetEntry | None,
    require_existing: bool,
) -> WritableSnippetScope:
    if requested_scope is not None:
        return requested_scope
    if require_existing and existing_entry is not None:
        if existing_entry.scope in {"global", "sase"}:
            return existing_entry.scope  # type: ignore[return-value]
    composed = None
    if "#[" in template:
        candidates = {**catalog.explicit_templates, trigger: template}
        composed = compose_snippet_catalog(candidates).templates.get(trigger)
    return infer_default_snippet_scope(template, composed)


def _refuse_collision(
    catalog: SnippetCatalog, trigger: str, destination_read_path: str
) -> None:
    existing = catalog.entry_for(trigger)
    if existing is None:
        source = catalog.alias_provenance.get(trigger)
        if source is not None:
            existing = catalog.entry_for(source)
    if existing is None:
        return
    origin = existing.origin
    origin_path = origin.path or ""
    if origin_path == destination_read_path:
        raise SnippetMutationError(
            f"snippet {existing.trigger!r} already exists in {destination_read_path}; "
            "pass force to overwrite"
        )
    winner = origin.display_path or origin.kind
    raise SnippetMutationError(
        f"snippet {existing.trigger!r} already exists in {winner}; "
        "pass force to shadow or overwrite"
    )


def _upsert_action(
    catalog: SnippetCatalog, trigger: str, *, destination_has: bool
) -> SnippetMutationAction:
    if destination_has:
        return "replaced"
    if catalog.entry_for(trigger) is not None:
        return "shadowed"
    return "created"


def _require_trigger(trigger: str, *, match_mode: SnippetMatchMode = "word") -> str:
    cleaned = trigger.strip()
    if not cleaned:
        raise SnippetMutationError("snippet trigger must be a nonblank string")
    validation: SnippetTriggerValidation = validate_snippet_trigger_for_mode(
        cleaned, match_mode
    )
    if not validation.valid:
        reason = validation.reason or "invalid_characters"
        raise SnippetMutationError(f"snippet trigger {cleaned!r} is invalid ({reason})")
    return cleaned


def _require_template(template: str) -> str:
    if not template.strip():
        raise SnippetMutationError("snippet template must be a nonblank string")
    return template
