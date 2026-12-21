"""Write-side helpers for prompt-bar snippet saves."""

from __future__ import annotations

from ._prompt_bar_save_macro_git import PromptBarSaveMacroGitMixin
from ._prompt_bar_save_macro_procs import PromptBarSaveMacroTaskMixin
from ._prompt_bar_save_macro_snippets_confirm import (
    PromptBarSaveSnippetPaneMixin,
)
from ._prompt_bar_save_macro_snippets_io import (
    existing_snippet_names,
    read_snippet_disk_snapshot,
    write_snippet_sync,
)
from ._prompt_bar_save_macro_snippets_save import (
    PromptBarSaveSnippetSaveMixin,
)


class PromptBarSaveSnippetMixin(
    PromptBarSaveSnippetPaneMixin,
    PromptBarSaveSnippetSaveMixin,
    PromptBarSaveMacroTaskMixin,
    PromptBarSaveMacroGitMixin,
):
    """Handle the write and cache refresh after the unified snippet panel."""

    _user_snippets: dict[str, str]
    _snippets_cache: dict[str, str] | None
    _pending_snippet_saves: dict[str, str]


__all__ = [
    "PromptBarSaveSnippetMixin",
    "existing_snippet_names",
    "read_snippet_disk_snapshot",
    "write_snippet_sync",
]
