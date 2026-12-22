"""Conflict-safe snippet add, update, move, and delete via Rust Snipstop."""

from __future__ import annotations

from sase.core.snippet_catalog_facade import SnippetConflictError
from sase.snippet._mutation_delete import delete_snippet
from sase.snippet._mutation_move import move_snippet
from sase.snippet._mutation_shared import (
    SnippetMutationError,
    SnippetReadOnlyError,
    SnippetValidationError,
    WritableSnippetScope,
)
from sase.snippet._mutation_upsert import add_snippet, update_snippet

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
]
