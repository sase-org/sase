"""Validated Python facade for the Rust Snipstop catalog and YAML mutator.

This module is the stable import path. The implementation lives in sibling
modules to keep each file under the 500-line cap, and is re-exported here:

- :mod:`sase.core._snipstop_models` — wire dataclasses and type aliases.
- :mod:`sase.core.snipstop_catalog` — catalog load, lookup, and path resolution.
- :mod:`sase.core.snipstop_mutations` — YAML plan/apply mutations.
"""

from __future__ import annotations

from sase.core._snippet_wire_common import (
    SNIPSTOP_WIRE_SCHEMA_VERSION,
    SnippetConflictError,
)
from sase.core._snipstop_models import (
    SnippetConfigSource,
    SnippetLookupKind,
    SnippetMatchMode,
    SnippetScope,
    SnipstopCatalogEntry,
    SnipstopCatalogResult,
    SnipstopConfigPath,
    SnipstopConflict,
    SnipstopLookupResult,
    SnipstopMutationApplyResult,
    SnipstopMutationPlan,
    SnipstopRewrittenCaller,
    SnipstopSettings,
    SnipstopWriteTarget,
)
from sase.core.snipstop_catalog import (
    load_snipstop_catalog,
    render_snipstop_entry_yaml,
    resolve_snipstop_config_path,
    resolve_snipstop_write_target,
    snipstop_content_digest,
    snipstop_lookup_trigger,
    snipstop_wire_schema_version,
    validate_snippet_trigger_for_mode,
)
from sase.core.snipstop_mutations import (
    apply_snipstop_delete,
    apply_snipstop_move,
    apply_snipstop_upsert,
    plan_snipstop_delete,
    plan_snipstop_move,
    plan_snipstop_upsert,
    retry_snipstop_chezmoi_apply,
)

__all__ = [
    "SNIPSTOP_WIRE_SCHEMA_VERSION",
    "SnippetConfigSource",
    "SnippetConflictError",
    "SnippetLookupKind",
    "SnippetMatchMode",
    "SnippetScope",
    "SnipstopCatalogEntry",
    "SnipstopCatalogResult",
    "SnipstopConfigPath",
    "SnipstopConflict",
    "SnipstopLookupResult",
    "SnipstopMutationApplyResult",
    "SnipstopMutationPlan",
    "SnipstopRewrittenCaller",
    "SnipstopSettings",
    "SnipstopWriteTarget",
    "apply_snipstop_delete",
    "apply_snipstop_move",
    "apply_snipstop_upsert",
    "load_snipstop_catalog",
    "plan_snipstop_delete",
    "plan_snipstop_move",
    "plan_snipstop_upsert",
    "render_snipstop_entry_yaml",
    "resolve_snipstop_config_path",
    "resolve_snipstop_write_target",
    "retry_snipstop_chezmoi_apply",
    "snipstop_content_digest",
    "snipstop_lookup_trigger",
    "snipstop_wire_schema_version",
    "validate_snippet_trigger_for_mode",
]
