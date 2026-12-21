"""Plan and apply Snipstop YAML mutations through Rust.

Split out of :mod:`sase.core.snipstop_facade` to keep each module under
the 500-line cap. Catalog load and lookup live in
:mod:`sase.core.snipstop_catalog`. The public import path remains
:mod:`sase.core.snipstop_facade`.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any

from sase.core._snippet_wire_common import (
    SnippetConflictError,
    require_bool,
    require_diagnostics,
    require_nonneg_int,
    require_optional_str,
    require_str,
    require_str_tuple,
)
from sase.core._snipstop_models import (
    SnippetMatchMode,
    SnippetScope,
    SnipstopConflict,
    SnipstopMutationApplyResult,
    SnipstopMutationPlan,
    SnipstopRewrittenCaller,
)
from sase.core.rust import require_rust_binding


def plan_snipstop_upsert(
    *,
    config_path: str | os.PathLike[str],
    trigger: str,
    body: str,
    scope: SnippetScope = "global",
    match_mode: SnippetMatchMode = "word",
    project_overlay_path: str | os.PathLike[str] | None = None,
    capitalize: bool | None = None,
    description: str | None = None,
    direct_tab: bool | None = None,
    force: bool = False,
    strict_missing_targets: bool = False,
    expected_digest: str | None = None,
) -> SnipstopMutationPlan:
    """Plan an insert or overwrite of *trigger* in Snipstop YAML."""
    return _plan_mutation(
        "plan_snipstop_upsert",
        _upsert_request(
            config_path=config_path,
            trigger=trigger,
            body=body,
            scope=scope,
            match_mode=match_mode,
            project_overlay_path=project_overlay_path,
            capitalize=capitalize,
            description=description,
            direct_tab=direct_tab,
            force=force,
            strict_missing_targets=strict_missing_targets,
            expected_digest=expected_digest,
        ),
    )


def apply_snipstop_upsert(
    *,
    config_path: str | os.PathLike[str],
    trigger: str,
    body: str,
    scope: SnippetScope = "global",
    match_mode: SnippetMatchMode = "word",
    project_overlay_path: str | os.PathLike[str] | None = None,
    capitalize: bool | None = None,
    description: str | None = None,
    direct_tab: bool | None = None,
    force: bool = False,
    strict_missing_targets: bool = False,
    expected_digest: str | None = None,
    raise_on_conflict: bool = True,
) -> SnipstopMutationApplyResult:
    """Apply an insert or overwrite of *trigger* in Snipstop YAML."""
    return _apply_mutation(
        "apply_snipstop_upsert",
        _upsert_request(
            config_path=config_path,
            trigger=trigger,
            body=body,
            scope=scope,
            match_mode=match_mode,
            project_overlay_path=project_overlay_path,
            capitalize=capitalize,
            description=description,
            direct_tab=direct_tab,
            force=force,
            strict_missing_targets=strict_missing_targets,
            expected_digest=expected_digest,
        ),
        raise_on_conflict=raise_on_conflict,
    )


def plan_snipstop_delete(
    *,
    config_path: str | os.PathLike[str],
    trigger: str,
    scope: SnippetScope = "global",
    project_overlay_path: str | os.PathLike[str] | None = None,
    force: bool = False,
    expected_digest: str | None = None,
) -> SnipstopMutationPlan:
    """Plan removal of *trigger* from *scope* in Snipstop YAML."""
    return _plan_mutation(
        "plan_snipstop_delete",
        _delete_request(
            config_path=config_path,
            trigger=trigger,
            scope=scope,
            project_overlay_path=project_overlay_path,
            force=force,
            expected_digest=expected_digest,
        ),
    )


def apply_snipstop_delete(
    *,
    config_path: str | os.PathLike[str],
    trigger: str,
    scope: SnippetScope = "global",
    project_overlay_path: str | os.PathLike[str] | None = None,
    force: bool = False,
    expected_digest: str | None = None,
    raise_on_conflict: bool = True,
) -> SnipstopMutationApplyResult:
    """Apply removal of *trigger* from *scope* in Snipstop YAML."""
    return _apply_mutation(
        "apply_snipstop_delete",
        _delete_request(
            config_path=config_path,
            trigger=trigger,
            scope=scope,
            project_overlay_path=project_overlay_path,
            force=force,
            expected_digest=expected_digest,
        ),
        raise_on_conflict=raise_on_conflict,
    )


def plan_snipstop_move(
    *,
    config_path: str | os.PathLike[str],
    from_scope: SnippetScope,
    from_trigger: str,
    to_scope: SnippetScope,
    to_trigger: str,
    project_overlay_path: str | os.PathLike[str] | None = None,
    force: bool = False,
    expected_digest: str | None = None,
) -> SnipstopMutationPlan:
    """Plan a rename and/or scope move of a snippet in Snipstop YAML."""
    return _plan_mutation(
        "plan_snipstop_move",
        _move_request(
            config_path=config_path,
            from_scope=from_scope,
            from_trigger=from_trigger,
            to_scope=to_scope,
            to_trigger=to_trigger,
            project_overlay_path=project_overlay_path,
            force=force,
            expected_digest=expected_digest,
        ),
    )


def apply_snipstop_move(
    *,
    config_path: str | os.PathLike[str],
    from_scope: SnippetScope,
    from_trigger: str,
    to_scope: SnippetScope,
    to_trigger: str,
    project_overlay_path: str | os.PathLike[str] | None = None,
    force: bool = False,
    expected_digest: str | None = None,
    raise_on_conflict: bool = True,
) -> SnipstopMutationApplyResult:
    """Apply a rename and/or scope move of a snippet in Snipstop YAML."""
    return _apply_mutation(
        "apply_snipstop_move",
        _move_request(
            config_path=config_path,
            from_scope=from_scope,
            from_trigger=from_trigger,
            to_scope=to_scope,
            to_trigger=to_trigger,
            project_overlay_path=project_overlay_path,
            force=force,
            expected_digest=expected_digest,
        ),
        raise_on_conflict=raise_on_conflict,
    )


def retry_snipstop_chezmoi_apply(apply_target: str | os.PathLike[str]) -> bool:
    """Retry applying the chezmoi source file *apply_target* via Rust."""
    binding = require_rust_binding("retry_snipstop_chezmoi_apply")
    payload: Any = binding(os.fspath(apply_target))
    if not isinstance(payload, Mapping):
        raise TypeError("retry_snipstop_chezmoi_apply returned a non-mapping payload")
    return require_bool(
        payload.get("applied"), "applied", context="retry_snipstop_chezmoi_apply"
    )


def _upsert_request(
    *,
    config_path: str | os.PathLike[str],
    trigger: str,
    body: str,
    scope: SnippetScope,
    match_mode: SnippetMatchMode,
    project_overlay_path: str | os.PathLike[str] | None,
    capitalize: bool | None,
    description: str | None,
    direct_tab: bool | None,
    force: bool,
    strict_missing_targets: bool,
    expected_digest: str | None,
) -> dict[str, object]:
    return {
        "config_path": os.fspath(config_path),
        "project_overlay_path": (
            os.fspath(project_overlay_path)
            if project_overlay_path is not None
            else None
        ),
        "scope": scope,
        "trigger": trigger,
        "body": body,
        "match_mode": match_mode,
        "capitalize": capitalize,
        "description": description,
        "direct_tab": direct_tab,
        "force": force,
        "strict_missing_targets": strict_missing_targets,
        "expected_digest": expected_digest,
    }


def _delete_request(
    *,
    config_path: str | os.PathLike[str],
    trigger: str,
    scope: SnippetScope,
    project_overlay_path: str | os.PathLike[str] | None,
    force: bool,
    expected_digest: str | None,
) -> dict[str, object]:
    return {
        "config_path": os.fspath(config_path),
        "project_overlay_path": (
            os.fspath(project_overlay_path)
            if project_overlay_path is not None
            else None
        ),
        "scope": scope,
        "trigger": trigger,
        "force": force,
        "expected_digest": expected_digest,
    }


def _move_request(
    *,
    config_path: str | os.PathLike[str],
    from_scope: SnippetScope,
    from_trigger: str,
    to_scope: SnippetScope,
    to_trigger: str,
    project_overlay_path: str | os.PathLike[str] | None,
    force: bool,
    expected_digest: str | None,
) -> dict[str, object]:
    return {
        "config_path": os.fspath(config_path),
        "project_overlay_path": (
            os.fspath(project_overlay_path)
            if project_overlay_path is not None
            else None
        ),
        "scope": from_scope,
        "trigger": from_trigger,
        "from_scope": from_scope,
        "from_trigger": from_trigger,
        "to_scope": to_scope,
        "to_trigger": to_trigger,
        "force": force,
        "expected_digest": expected_digest,
    }


def _plan_mutation(
    binding_name: str,
    request: dict[str, object],
) -> SnipstopMutationPlan:
    binding = require_rust_binding(binding_name)
    payload: Any = binding(request)
    if not isinstance(payload, Mapping):
        raise TypeError(f"{binding_name} returned a non-mapping payload")
    raw_callers = payload.get("rewritten_callers")
    if not isinstance(raw_callers, Sequence) or isinstance(raw_callers, str | bytes):
        raise TypeError(f"{binding_name} field 'rewritten_callers' must be a list")
    rewritten: list[SnipstopRewrittenCaller] = []
    for idx, caller in enumerate(raw_callers):
        if not isinstance(caller, Mapping):
            raise TypeError(
                f"{binding_name} field 'rewritten_callers[{idx}]' must be a mapping"
            )
        rewritten.append(
            SnipstopRewrittenCaller(
                trigger=require_str(
                    caller.get("trigger"),
                    f"rewritten_callers[{idx}].trigger",
                    context=binding_name,
                ),
                scope=require_str(
                    caller.get("scope"),
                    f"rewritten_callers[{idx}].scope",
                    context=binding_name,
                ),
                replacements=require_nonneg_int(
                    caller.get("replacements"),
                    f"rewritten_callers[{idx}].replacements",
                    context=binding_name,
                ),
            )
        )
    return SnipstopMutationPlan(
        read_path=require_str(
            payload.get("read_path"), "read_path", context=binding_name
        ),
        write_path=require_str(
            payload.get("write_path"), "write_path", context=binding_name
        ),
        apply_target=require_optional_str(
            payload.get("apply_target"), "apply_target", context=binding_name
        ),
        via_chezmoi=require_bool(
            payload.get("via_chezmoi"), "via_chezmoi", context=binding_name
        ),
        use_chezmoi=require_bool(
            payload.get("use_chezmoi"), "use_chezmoi", context=binding_name
        ),
        before_digest=require_str(
            payload.get("before_digest"), "before_digest", context=binding_name
        ),
        after_digest=require_str(
            payload.get("after_digest"), "after_digest", context=binding_name
        ),
        unified_diff=require_str(
            payload.get("unified_diff"), "unified_diff", context=binding_name
        ),
        rewritten_callers=tuple(rewritten),
        inbound_callers=require_str_tuple(
            payload.get("inbound_callers"), "inbound_callers", context=binding_name
        ),
        diagnostics=require_diagnostics(
            payload.get("diagnostics"), context=binding_name
        ),
    )


def _apply_mutation(
    binding_name: str,
    request: dict[str, object],
    *,
    raise_on_conflict: bool,
) -> SnipstopMutationApplyResult:
    binding = require_rust_binding(binding_name)
    payload: Any = binding(request)
    if not isinstance(payload, Mapping):
        raise TypeError(f"{binding_name} returned a non-mapping payload")
    raw_conflict = payload.get("conflict")
    conflict: SnipstopConflict | None = None
    if raw_conflict is not None:
        if not isinstance(raw_conflict, Mapping):
            raise TypeError(
                f"{binding_name} field 'conflict' must be a mapping or null"
            )
        conflict = SnipstopConflict(
            path=require_str(
                raw_conflict.get("path"), "conflict.path", context=binding_name
            ),
            expected=require_str(
                raw_conflict.get("expected"), "conflict.expected", context=binding_name
            ),
            actual=require_str(
                raw_conflict.get("actual"), "conflict.actual", context=binding_name
            ),
        )
        if raise_on_conflict:
            raise SnippetConflictError(
                conflict.path, conflict.expected, conflict.actual
            )
    return SnipstopMutationApplyResult(
        read_path=require_str(
            payload.get("read_path"), "read_path", context=binding_name
        ),
        write_path=require_str(
            payload.get("write_path"), "write_path", context=binding_name
        ),
        apply_target=require_optional_str(
            payload.get("apply_target"), "apply_target", context=binding_name
        ),
        source_saved=require_bool(
            payload.get("source_saved"), "source_saved", context=binding_name
        ),
        written_digest=require_optional_str(
            payload.get("written_digest"), "written_digest", context=binding_name
        ),
        via_chezmoi=require_bool(
            payload.get("via_chezmoi"), "via_chezmoi", context=binding_name
        ),
        chezmoi_applied=require_bool(
            payload.get("chezmoi_applied"), "chezmoi_applied", context=binding_name
        ),
        apply_error=require_optional_str(
            payload.get("apply_error"), "apply_error", context=binding_name
        ),
        conflict=conflict,
    )


__all__ = [
    "apply_snipstop_delete",
    "apply_snipstop_move",
    "apply_snipstop_upsert",
    "plan_snipstop_delete",
    "plan_snipstop_move",
    "plan_snipstop_upsert",
    "retry_snipstop_chezmoi_apply",
]
