"""Project-aware snippet catalog loader backed by Rust ``snipstop-core``.

Resolves a project workspace without changing process CWD, loads the Snipstop
user catalog (plus opt-in project ``.snipstop.yml`` overlays), merges read-only
``macro`` ``snippet:`` projections beneath Snipstop, and preserves exact Rust
Snipstop semantics for suffix triggers, scope, capitalization, and Capture
eligibility.
"""

from __future__ import annotations

from sase.snippet._catalog_build import empty_snippet_catalog
from sase.snippet._catalog_context import (
    resolve_snippet_catalog_context,
    resolve_snipstop_project_dir,
)
from sase.snippet._catalog_load import load_snippet_catalog
from sase.snippet._catalog_projection import (
    editor_helper_entries,
    prompt_catalog_projection,
)

__all__ = [
    "editor_helper_entries",
    "empty_snippet_catalog",
    "load_snippet_catalog",
    "prompt_catalog_projection",
    "resolve_snippet_catalog_context",
    "resolve_snipstop_project_dir",
]
