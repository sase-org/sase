"""Conflict-safe snippet add, update, move, and delete via Rust Snipstop."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import shlex
from typing import Literal

from sase.config import core as config_core
from sase.core.snippet_catalog_facade import (
    SnippetConflictError,
    SnippetDiagnostic,
    SnippetMatchMode,
    SnippetScope,
    SnippetTriggerValidation,
    apply_snipstop_delete,
    apply_snipstop_move,
    apply_snipstop_upsert,
    compose_snippet_catalog,
    plan_snipstop_delete,
    plan_snipstop_move,
    plan_snipstop_upsert,
    validate_snippet_trigger_for_mode,
)
from sase.macro.save_index import invalidate_save_index
from sase.macro.snippet_targets import SnippetSaveTarget, resolve_snippet_save_target
from sase.snippet.catalog import (
    load_snippet_catalog,
    resolve_snippet_catalog_context,
    resolve_snipstop_project_dir,
)
from sase.snippet.lookup import SnippetLookupError, lookup_snippet
from sase.snippet.models import (
    SnippetCatalog,
    SnippetCatalogContext,
    SnippetEntry,
    SnippetMutationAction,
    SnippetMutationOutcome,
    SnippetRelations,
    is_macro_derived_kind,
)
from sase.snippet.scope import infer_default_snippet_scope

WritableSnippetScope = Literal["global", "sase"]


class SnippetMutationError(RuntimeError):
    """Raised when a snippet add, update, move, or delete cannot be applied."""


class SnippetValidationError(SnippetMutationError):
    """Raised when the candidate snippet set fails the Rust contract."""

    def __init__(self, diagnostics: tuple[SnippetDiagnostic, ...]) -> None:
        self.diagnostics = diagnostics
        if diagnostics:
            message = "; ".join(f"{item.code}: {item.message}" for item in diagnostics)
        else:
            message = "snippet validation failed"
        super().__init__(message)


class SnippetReadOnlyError(SnippetMutationError):
    """Raised when a delete or update targets a read-only macro definition."""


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


def upsert_snippet_at_path(
    config_path: str | Path,
    trigger: str,
    template: str,
    *,
    scope: WritableSnippetScope | None = None,
    match_mode: SnippetMatchMode = "word",
    capitalize: bool | None = None,
    description: str | None = None,
    direct_tab: bool | None = None,
    force: bool = True,
    dry_run: bool = False,
    expected_digest: str | None = None,
) -> SnippetMutationOutcome:
    """Write *trigger* to an already-resolved Snipstop YAML path."""
    cleaned_trigger = _require_trigger(trigger, match_mode=match_mode)
    cleaned_template = _require_template(template)
    target_path = Path(config_path).expanduser()
    catalog = load_snippet_catalog(config_path=target_path)
    effective_scope = _resolve_effective_scope(
        requested_scope=scope,
        template=cleaned_template,
        trigger=cleaned_trigger,
        catalog=catalog,
        existing_entry=catalog.entry_for(cleaned_trigger),
        require_existing=False,
    )
    if not force:
        _refuse_collision(catalog, cleaned_trigger, str(target_path))
    return _apply_upsert(
        catalog=catalog,
        context=catalog.context,
        config_path=target_path,
        project_overlay_path=None,
        trigger=cleaned_trigger,
        template=cleaned_template,
        scope=effective_scope,
        match_mode=match_mode,
        capitalize=capitalize,
        description=description,
        direct_tab=direct_tab,
        source_kind="configured",
        force=force,
        dry_run=dry_run,
        expected_digest=expected_digest,
        require_existing=False,
    )


def delete_snippet(
    project_ref: str | None,
    trigger: str,
    *,
    scope: WritableSnippetScope | None = None,
    target: str | None = None,
    all_scopes: bool = False,
    all_layers: bool = False,
    force: bool = False,
    dry_run: bool = False,
    expected_digest: str | None = None,
) -> SnippetMutationOutcome:
    """Remove a writable Snipstop definition for *trigger*."""
    cleaned = trigger.strip()
    if not cleaned:
        raise SnippetMutationError("snippet trigger must be a nonblank string")
    context = resolve_snippet_catalog_context(project_ref)
    target_override = _normalize_target_arg(target)
    catalog = load_snippet_catalog(project_ref, config_path=target_override)
    entry = lookup_snippet(catalog, cleaned)

    writable_files = _writable_files_for_delete(
        entry=entry,
        context=context,
        target_override=target_override,
    )
    if not writable_files:
        origin = entry.origin
        raise SnippetReadOnlyError(
            f"cannot delete {entry.trigger}: definition comes from "
            f"{origin.display_path or origin.kind}"
        )

    overlay_path = resolve_snipstop_project_dir(context)
    overlay_arg = overlay_path / ".snipstop.yml" if overlay_path else None
    scopes_to_probe: tuple[SnippetScope, ...] = (
        (scope,) if scope is not None else ("global", "sase")
    )

    plans = []
    for file_path in writable_files:
        per_file_overlay = None if file_path == overlay_arg else overlay_arg
        for candidate_scope in scopes_to_probe:
            try:
                plan = plan_snipstop_delete(
                    config_path=file_path,
                    trigger=entry.trigger,
                    scope=candidate_scope,
                    project_overlay_path=per_file_overlay,
                    force=force,
                    expected_digest=expected_digest,
                )
            except Exception as exc:
                msg = str(exc)
                if "not found in" in msg:
                    continue
                raise SnippetMutationError(msg) from exc
            plans.append((file_path, candidate_scope, per_file_overlay, plan))

    if not plans:
        if scope is not None:
            raise SnippetMutationError(
                f"snippet {entry.trigger!r} was not found in scope {scope!r}"
            )
        origin = entry.origin
        raise SnippetReadOnlyError(
            f"cannot delete {entry.trigger}: definition comes from "
            f"{origin.display_path or origin.kind}"
        )

    if len(plans) > 1 and scope is None and not (all_scopes or all_layers):
        found_scopes = sorted({item[1] for item in plans})
        if len(found_scopes) > 1:
            joined = ", ".join(found_scopes)
            raise SnippetMutationError(
                f"snippet {entry.trigger!r} exists in multiple scopes ({joined}); "
                "specify -s/--scope or -a/--all"
            )
        plans = [plans[-1]]

    _primary_file, primary_scope, _overlay, primary_plan = plans[-1]
    removed_paths_list = [plan.write_path for *_rest, plan in plans]
    removed_set = {Path(p) for p in removed_paths_list}
    revealed = _revealed_after_delete(entry, removed_set)
    backlinks = primary_plan.inbound_callers or entry.relations.inbound

    digest = primary_plan.after_digest if not dry_run else primary_plan.before_digest
    source_saved = not dry_run
    chezmoi_applied = False
    apply_error: str | None = None

    if not dry_run:
        per_file_digest: dict[Path, str | None] = {}
        for file_path, del_scope, per_file_overlay, delete_plan in plans:
            file_expected = per_file_digest.get(
                file_path,
                delete_plan.before_digest
                if expected_digest is None
                else expected_digest,
            )
            result = apply_snipstop_delete(
                config_path=file_path,
                trigger=entry.trigger,
                scope=del_scope,
                project_overlay_path=per_file_overlay,
                force=force,
                expected_digest=file_expected,
                raise_on_conflict=True,
            )
            per_file_digest[file_path] = result.written_digest
            source_saved = result.source_saved
            chezmoi_applied = result.chezmoi_applied
            apply_error = result.apply_error
            if result.written_digest is not None:
                digest = result.written_digest
        _invalidate_after_write(
            *(str(item[0]) for item in plans),
            *removed_paths_list,
        )

    project_name = context.name or project_ref or ""
    return SnippetMutationOutcome(
        project_name=project_name,
        trigger=entry.trigger,
        template=entry.raw_template,
        action="deleted",
        read_path=primary_plan.read_path,
        write_path=primary_plan.write_path,
        apply_target=primary_plan.apply_target,
        source_kind=entry.origin.kind,
        via_chezmoi=primary_plan.via_chezmoi,
        restore_command=_restore_command(
            entry.trigger,
            entry.raw_template,
            project_name,
            primary_plan.read_path,
            scope=primary_scope,
            force=revealed is not None,
        ),
        affected_backlinks=backlinks,
        revealed=revealed,
        removed_paths=tuple(removed_paths_list),
        dry_run=dry_run,
        content_digest=digest,
        created=False,
        scope=primary_scope,
        match_mode=entry.match_mode,
        source_saved=source_saved,
        chezmoi_applied=chezmoi_applied,
        apply_error=apply_error,
        unified_diff=primary_plan.unified_diff,
    )


def move_snippet(
    project_ref: str | None,
    trigger: str,
    *,
    from_scope: WritableSnippetScope,
    to_scope: WritableSnippetScope,
    to_trigger: str | None = None,
    target: str | None = None,
    force: bool = False,
    dry_run: bool = False,
    expected_digest: str | None = None,
) -> SnippetMutationOutcome:
    """Rename and/or move a writable snippet between scopes via Rust Snipstop."""
    context = resolve_snippet_catalog_context(project_ref)
    target_override = _normalize_target_arg(target)
    save_target = _mutation_target(target_override)
    overlay_dir = resolve_snipstop_project_dir(context)
    overlay_path = overlay_dir / ".snipstop.yml" if overlay_dir else None
    if save_target.read_path == overlay_path:
        overlay_path = None

    new_trigger = (to_trigger or trigger).strip()
    catalog = load_snippet_catalog(project_ref, config_path=target_override)
    existing = lookup_snippet(catalog, trigger.strip())
    try:
        plan = plan_snipstop_move(
            config_path=save_target.read_path,
            from_scope=from_scope,
            from_trigger=existing.trigger,
            to_scope=to_scope,
            to_trigger=new_trigger,
            project_overlay_path=overlay_path,
            force=force,
            expected_digest=expected_digest,
        )
    except Exception as exc:
        raise SnippetMutationError(str(exc)) from exc

    digest = plan.after_digest if not dry_run else plan.before_digest
    source_saved = not dry_run
    chezmoi_applied = False
    apply_error: str | None = None
    if not dry_run:
        result = apply_snipstop_move(
            config_path=save_target.read_path,
            from_scope=from_scope,
            from_trigger=existing.trigger,
            to_scope=to_scope,
            to_trigger=new_trigger,
            project_overlay_path=overlay_path,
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
        _invalidate_after_write(plan.write_path, plan.read_path)

    project_name = context.name or project_ref or ""
    return SnippetMutationOutcome(
        project_name=project_name,
        trigger=new_trigger,
        template=existing.raw_template,
        action="replaced",
        read_path=plan.read_path,
        write_path=plan.write_path,
        apply_target=plan.apply_target,
        source_kind=save_target.source,
        via_chezmoi=plan.via_chezmoi,
        restore_command="",
        affected_backlinks=tuple(item.trigger for item in plan.rewritten_callers),
        revealed=None,
        removed_paths=(),
        dry_run=dry_run,
        content_digest=digest,
        created=False,
        scope=to_scope,
        match_mode=existing.match_mode,
        source_saved=source_saved,
        chezmoi_applied=chezmoi_applied,
        apply_error=apply_error,
        unified_diff=plan.unified_diff,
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
    target_override = _normalize_target_arg(target)
    save_target = _mutation_target(target_override)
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
        _invalidate_after_write(plan.write_path, plan.read_path)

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
        restore_command=_restore_command(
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


def _mutation_target(target: str | None) -> SnippetSaveTarget:
    """Reject unusable explicit destinations before a write can fall back."""
    try:
        resolved = resolve_snippet_save_target(target)
    except (RuntimeError, ValueError, OSError) as exc:
        raise SnippetMutationError(str(exc)) from exc
    if resolved.fallback_reason:
        raise SnippetMutationError(
            f"invalid snippet target {target!r}: {resolved.fallback_reason}"
        )
    return resolved


def _normalize_target_arg(target: str | None) -> str | None:
    if target is None:
        return None
    stripped = target.strip()
    if not stripped:
        return None
    candidate = Path(stripped).expanduser()
    if str(candidate) != stripped:
        return str(candidate)
    return stripped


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


def _writable_files_for_delete(
    *,
    entry: SnippetEntry,
    context: SnippetCatalogContext,
    target_override: str | None,
) -> list[Path]:
    if target_override is not None:
        return [_mutation_target(target_override).read_path]
    paths: list[Path] = []
    for contrib in entry.contributions:
        if is_macro_derived_kind(contrib.kind) or contrib.kind == "pending":
            continue
        if contrib.writable and contrib.path:
            p = Path(contrib.path)
            if p not in paths:
                paths.append(p)
    if not paths and context.workspace_dir is not None:
        overlay = resolve_snipstop_project_dir(context)
        if overlay is not None:
            paths.append(overlay / ".snipstop.yml")
    return paths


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


def _revealed_after_delete(
    entry: SnippetEntry, removed_paths: set[Path]
) -> SnippetEntry | None:
    kept = [
        item
        for item in entry.contributions
        if not item.path or Path(item.path) not in removed_paths
    ]
    if not kept:
        return None
    winner = replace(kept[-1], shadowed_by=None)
    return SnippetEntry(
        trigger=entry.trigger,
        raw_template=winner.template,
        composed_template=winner.template,
        origin=winner,
        aliases=(),
        contributions=tuple(kept),
        relations=SnippetRelations((), (), ()),
        diagnostics=(),
        scope=winner.scope,
        match_mode=winner.match_mode,
        capitalize=winner.capitalize,
        direct_tab=winner.direct_tab,
    )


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


def _restore_command(
    trigger: str,
    template: str,
    project_name: str,
    read_path: str,
    *,
    scope: str = "global",
    force: bool = False,
) -> str:
    parts = ["sase", "snippet", "add", trigger, template]
    if scope in {"global", "sase"}:
        parts.extend(["-s", scope])
    if force:
        parts.append("-F")
    if project_name:
        parts.extend(["-p", project_name])
    if read_path:
        parts.extend(["-t", read_path])
    return " ".join(shlex.quote(part) for part in parts)


def _invalidate_after_write(*paths: str) -> None:
    for path in paths:
        invalidate_save_index(path)
    config_core.clear_config_cache()


__all__ = [
    "SnippetConflictError",
    "SnippetMutationError",
    "SnippetReadOnlyError",
    "SnippetValidationError",
    "WritableSnippetScope",
    "add_snippet",
    "delete_snippet",
    "move_snippet",
    "update_snippet",
    "upsert_snippet_at_path",
]
