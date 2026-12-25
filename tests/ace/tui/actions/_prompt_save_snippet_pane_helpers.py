"""Shared fixtures for prompt-bar snippet-pane save tests.

Split from ``tests.ace.tui.actions.test_prompt_save_snippet_pane``; the split
test modules import these directly. Names are public so the split modules can
share them without importing ``_``-prefixed names across files.
"""

from __future__ import annotations

from pathlib import Path

import yaml  # type: ignore[import-untyped]
from textual.pilot import Pilot

from sase.ace.tui.modals.snippet_name_modal import SnippetNameResult
from sase.ace.tui.widgets.prompt_input_bar import PromptInputBar
from sase.ace.tui.widgets.prompt_stack import SourceFingerprint
from sase.macro.snippet_targets import SnippetSaveTarget


def write_snippet_config(path: Path, snippets: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump({"snippets": snippets}),
        encoding="utf-8",
    )


def pane_target(path: Path) -> SnippetSaveTarget:
    return SnippetSaveTarget(
        read_path=path,
        write_path=path,
        apply_target=None,
        via_chezmoi=False,
        display_path=str(path),
        source="configured",
        fallback_reason=None,
    )


async def open_snippet_pane(
    pilot: Pilot[None],
    bar: PromptInputBar,
    path: Path,
    *,
    trigger: str = "todo",
    existing_body: str | None = None,
    body: str,
) -> None:
    result = SnippetNameResult(
        trigger=trigger,
        target=pane_target(path),
        exists=existing_body is not None,
        existing_body=existing_body,
        derived_from=None,
    )
    fingerprint = SourceFingerprint.from_path(path)
    assert bar.open_snippet_target_pane(
        result,
        origin_pane_id=bar.active_text_area().id or "",
        destination_exists=existing_body is not None,
        loaded_fingerprint=fingerprint,
    )
    await pilot.pause()
    bar.active_text_area().text = body
    bar._sync_state_from_widgets()
