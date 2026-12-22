"""Remove one snippet from its writable Snipstop layers."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from sase.core.snippet_catalog_facade import (
    SnippetScope,
    apply_snipstop_delete,
    plan_snipstop_delete,
)
from sase.snippet._mutation_shared import (
    SnippetMutationError,
    SnippetReadOnlyError,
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
from sase.snippet.lookup import lookup_snippet
from sase.snippet.models import (
    SnippetCatalogContext,
    SnippetEntry,
    SnippetMutationOutcome,
    SnippetRelations,
    is_macro_derived_kind,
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
    target_override = normalize_target_arg(target)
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
        invalidate_after_write(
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
        restore_command=restore_command(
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


def _writable_files_for_delete(
    *,
    entry: SnippetEntry,
    context: SnippetCatalogContext,
    target_override: str | None,
) -> list[Path]:
    if target_override is not None:
        return [resolve_mutation_target(target_override).read_path]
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
