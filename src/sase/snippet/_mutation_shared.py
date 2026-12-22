"""Error types and write-path helpers shared by every snippet mutation."""

from __future__ import annotations

from pathlib import Path
import shlex
from typing import Literal

from sase.config import core as config_core
from sase.core.snippet_catalog_facade import SnippetDiagnostic
from sase.macro.save_index import invalidate_save_index
from sase.macro.snippet_targets import SnippetSaveTarget, resolve_snippet_save_target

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


def resolve_mutation_target(target: str | None) -> SnippetSaveTarget:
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


def normalize_target_arg(target: str | None) -> str | None:
    """Strip and user-expand an explicit target, mapping blank to ``None``."""
    if target is None:
        return None
    stripped = target.strip()
    if not stripped:
        return None
    candidate = Path(stripped).expanduser()
    if str(candidate) != stripped:
        return str(candidate)
    return stripped


def restore_command(
    trigger: str,
    template: str,
    project_name: str,
    read_path: str,
    *,
    scope: str = "global",
    force: bool = False,
) -> str:
    """Return the ``sase snippet add`` command that recreates a definition."""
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


def invalidate_after_write(*paths: str) -> None:
    """Drop save-index and config caches that a snippet write made stale."""
    for path in paths:
        invalidate_save_index(path)
    config_core.clear_config_cache()
