"""Rename one snippet or move it between writable scopes."""

from __future__ import annotations

from sase.core.snippet_catalog_facade import (
    apply_snipstop_move,
    plan_snipstop_move,
)
from sase.snippet._mutation_shared import (
    SnippetMutationError,
    WritableSnippetScope,
    invalidate_after_write,
    normalize_target_arg,
    resolve_mutation_target,
)
from sase.snippet.catalog import (
    load_snippet_catalog,
    resolve_snippet_catalog_context,
    resolve_snipstop_project_dir,
)
from sase.snippet.lookup import lookup_snippet
from sase.snippet.models import SnippetMutationOutcome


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
    target_override = normalize_target_arg(target)
    save_target = resolve_mutation_target(target_override)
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
        invalidate_after_write(plan.write_path, plan.read_path)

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
