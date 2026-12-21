"""Snippet-pane save-confirm flow for the prompt bar."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ._prompt_bar_save_macro_snippets_io import (
    SnippetSaveDiskState,
    read_snippet_disk_snapshot,
)

if TYPE_CHECKING:
    from sase.ace.tui.widgets import PromptInputBar
    from sase.ace.tui.widgets.prompt_stack import SnippetPaneTarget, SourceFingerprint


@dataclass(frozen=True, slots=True)
class _SnippetPaneSaveSnapshot:
    bar: PromptInputBar
    item_id: str
    generation: int
    target: SnippetPaneTarget
    body: str


def _snippet_save_project(host: object) -> str | None:
    context = getattr(host, "_prompt_context", None)
    if context is None or getattr(context, "is_home_mode", False):
        return None
    return getattr(context, "project_name", None)


def _refresh_snippet_save_warning(
    project: str | None,
    target: SnippetPaneTarget,
) -> str | None:
    """Recompute the redefinition warning from a freshly loaded catalog."""
    from sase.macro.snippet_targets import load_snippet_config_locations
    from sase.snippet.catalog import load_snippet_catalog
    from sase.snippet.redefinition import (
        snippet_redefinition,
        snippet_redefinition_warning,
    )

    catalog = load_snippet_catalog(project)
    locations = load_snippet_config_locations(project)
    redef = snippet_redefinition(
        catalog,
        target.trigger,
        target.write_path,
        locations=locations,
    )
    return snippet_redefinition_warning(redef, target.display_path)


def _load_snippet_save_disk_state(
    target: SnippetPaneTarget,
    project: str | None = None,
) -> tuple[SnippetSaveDiskState, str | None]:
    current = read_snippet_disk_snapshot(target.write_path, target.trigger)
    current_signature = (
        None
        if current.current_fingerprint is None
        else (current.current_fingerprint.mtime_ns, current.current_fingerprint.size)
    )
    loaded_signature = (
        None
        if target.loaded_fingerprint is None
        else (target.loaded_fingerprint.mtime_ns, target.loaded_fingerprint.size)
    )
    changed_on_disk = current_signature != loaded_signature
    disk_state = SnippetSaveDiskState(
        existing_body=current.existing_body,
        changed_on_disk=changed_on_disk,
        current_fingerprint=current.current_fingerprint,
        source_digest=current.source_digest,
        source_scope=current.source_scope,
    )
    try:
        warning = _refresh_snippet_save_warning(project, target)
    except Exception:
        warning = _snippet_save_warning(target)
    return disk_state, warning


def _snippet_save_warning(target: SnippetPaneTarget) -> str | None:
    if target.save_warning:
        return target.save_warning
    if target.derived_from:
        return (
            f"⚠ ⇥ {target.trigger} comes from {target.derived_from} — "
            "this entry will override it"
        )
    if target.loaded_body is not None and not target.exists:
        return (
            f"⚠ ⇥ {target.trigger} was loaded from another config — "
            f"saving writes {target.display_path}"
        )
    return None


class PromptBarSaveSnippetPaneMixin:
    """Open the save-confirmation panel for the active snippet pane."""

    async def on_prompt_input_bar_snippet_pane_save_requested(
        self,
        event: object,
    ) -> None:
        """Open the save-confirmation panel for the active snippet pane."""
        from ...widgets import PromptInputBar

        if not isinstance(event, PromptInputBar.SnippetPaneSaveRequested):
            return
        self._spawn_macro_save_task(self._open_snippet_save_confirm(event))  # type: ignore[attr-defined]

    async def _open_snippet_save_confirm(self, event: object) -> None:
        from ...modals import SnippetSaveConfirmModal, SnippetSaveConfirmState
        from ...widgets import PromptInputBar

        if not isinstance(event, PromptInputBar.SnippetPaneSaveRequested):
            return
        snapshot = self._snippet_pane_save_snapshot(
            event.origin_bar,
            event.origin_pane_id,
        )
        if snapshot is None:
            return
        project = _snippet_save_project(self)
        disk_state, warning = await asyncio.to_thread(
            _load_snippet_save_disk_state,
            snapshot.target,
            project,
        )
        if not self._snippet_pane_snapshot_current(snapshot):
            self.notify(  # type: ignore[attr-defined]
                "Snippet draft changed - press Enter again to save",
                severity="warning",
            )
            return
        state = SnippetSaveConfirmState(
            trigger=snapshot.target.trigger,
            display_path=snapshot.target.display_path,
            body=snapshot.body,
            exists=disk_state.existing_body is not None,
            existing_body=disk_state.existing_body,
            changed_on_disk=disk_state.changed_on_disk,
            warning=warning,
            scope=snapshot.target.scope,
            scope_overridden=snapshot.target.scope_overridden,
            source_digest=disk_state.source_digest,
            original_scope=(
                disk_state.source_scope
                if disk_state.existing_body is not None
                else None
            ),
        )
        modal = SnippetSaveConfirmModal(state)

        def _on_confirm(choice: object | None) -> None:
            if choice == "reload":
                self._spawn_macro_save_task(  # type: ignore[attr-defined]
                    self._refresh_snippet_pane_disk_state(
                        snapshot,
                        scope=modal.scope,
                        scope_overridden=modal.scope_overridden,
                    )
                )
                return
            if choice == "close":
                snapshot.bar.close_snippet_target("saved")
                return
            if choice == "save":
                self._spawn_macro_save_task(  # type: ignore[attr-defined]
                    self._save_confirmed_snippet_pane(
                        snapshot,
                        scope=modal.scope,
                        expected_digest=disk_state.source_digest or None,
                        scope_overridden=modal.scope_overridden,
                        original_scope=(
                            disk_state.source_scope
                            if disk_state.existing_body is not None
                            else None
                        ),
                    )
                )

        self.push_screen(  # type: ignore[attr-defined]
            modal,
            _on_confirm,
        )

    def _snippet_pane_save_snapshot(
        self,
        bar: PromptInputBar,
        origin_pane_id: str,
    ) -> _SnippetPaneSaveSnapshot | None:
        if not bar.is_mounted:
            return None
        bar._sync_state_from_widgets()
        snippet = bar._stack.snippet_item
        if snippet is None or snippet.snippet_target is None:
            return None
        if origin_pane_id and bar._pane_id(snippet) != origin_pane_id:
            return None
        return _SnippetPaneSaveSnapshot(
            bar=bar,
            item_id=snippet.item_id,
            generation=bar._generation,
            target=snippet.snippet_target,
            body=snippet.text.strip(),
        )

    @staticmethod
    def _snippet_pane_snapshot_current(
        snapshot: _SnippetPaneSaveSnapshot,
    ) -> bool:
        bar = snapshot.bar
        if not bar.is_mounted or bar._generation != snapshot.generation:
            return False
        snippet = bar._stack.snippet_item
        return (
            snippet is not None
            and snippet.item_id == snapshot.item_id
            and snippet.snippet_target == snapshot.target
            and snippet.text.strip() == snapshot.body
        )

    async def _refresh_snippet_pane_disk_state(
        self,
        snapshot: _SnippetPaneSaveSnapshot,
        *,
        scope: str,
        scope_overridden: bool,
    ) -> None:
        disk_state, _warning = await asyncio.to_thread(
            _load_snippet_save_disk_state,
            snapshot.target,
            _snippet_save_project(self),
        )
        if not self._snippet_pane_snapshot_current(snapshot):
            return
        refreshed = snapshot.bar.refresh_snippet_target_disk_state(
            loaded_fingerprint=disk_state.current_fingerprint,
            source_digest=disk_state.source_digest,
            exists=disk_state.existing_body is not None,
            scope=scope,
            scope_overridden=scope_overridden,
            source_scope=disk_state.source_scope,
        )
        if refreshed and self._snippet_pane_snapshot_current_after_refresh(
            snapshot, scope=scope, scope_overridden=scope_overridden
        ):
            self.notify(  # type: ignore[attr-defined]
                f"Kept draft for '{snapshot.target.trigger}' · digest refreshed"
            )

    @staticmethod
    def _snippet_pane_snapshot_current_after_refresh(
        snapshot: _SnippetPaneSaveSnapshot,
        *,
        scope: str,
        scope_overridden: bool,
    ) -> bool:
        bar = snapshot.bar
        if not bar.is_mounted or bar._generation != snapshot.generation:
            return False
        snippet = bar._stack.snippet_item
        return (
            snippet is not None
            and snippet.item_id == snapshot.item_id
            and snippet.snippet_target is not None
            and snippet.snippet_target.scope == scope
            and snippet.snippet_target.scope_overridden == scope_overridden
        )

    async def _save_confirmed_snippet_pane(
        self,
        snapshot: _SnippetPaneSaveSnapshot,
        *,
        scope: str,
        expected_digest: str | None,
        scope_overridden: bool = False,
        original_scope: str | None = None,
    ) -> None:
        def _on_digest_refreshed(
            loaded_fingerprint: SourceFingerprint | None,
            source_digest: str,
            source_scope: str | None,
        ) -> bool:
            if not self._snippet_pane_snapshot_current(snapshot):
                return False
            return snapshot.bar.refresh_snippet_target_disk_state(
                loaded_fingerprint=loaded_fingerprint,
                source_digest=source_digest,
                scope=scope,
                scope_overridden=scope_overridden,
                source_scope=source_scope,
            )

        success = await self.save_snippet(  # type: ignore[attr-defined]
            write_path=snapshot.target.write_path,
            read_path=snapshot.target.read_path,
            location_path=snapshot.target.write_path,
            display_path=snapshot.target.display_path,
            trigger=snapshot.target.trigger,
            body=snapshot.body,
            exists=snapshot.target.exists,
            apply_target=snapshot.target.apply_target,
            via_chezmoi=snapshot.target.via_chezmoi,
            scope=scope,
            scope_overridden=scope_overridden,
            original_scope=original_scope,
            expected_digest=expected_digest,
            on_digest_refreshed=_on_digest_refreshed,
        )
        if success and self._snippet_pane_snapshot_current(snapshot):
            snapshot.bar.close_snippet_target("saved")


__all__ = ["PromptBarSaveSnippetPaneMixin"]
