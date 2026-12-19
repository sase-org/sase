"""Write-side helpers for prompt-bar snippet saves."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from ._prompt_bar_save_macro_git import PromptBarSaveMacroGitMixin
from ._prompt_bar_save_macro_procs import PromptBarSaveMacroTaskMixin

if TYPE_CHECKING:
    from collections.abc import Callable

    from sase.ace.tui.modals.unified_macro_save_modal import (
        UnifiedMacroSaveResult,
    )
    from sase.ace.tui.widgets import PromptInputBar
    from sase.ace.tui.widgets.prompt_stack import SnippetPaneTarget, SourceFingerprint

log = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _SnippetPaneSaveSnapshot:
    bar: PromptInputBar
    item_id: str
    generation: int
    target: SnippetPaneTarget
    body: str


@dataclass(frozen=True, slots=True)
class _SnippetSaveDiskState:
    existing_body: str | None
    changed_on_disk: bool
    current_fingerprint: SourceFingerprint | None
    source_digest: str = ""


class PromptBarSaveSnippetMixin(
    PromptBarSaveMacroTaskMixin,
    PromptBarSaveMacroGitMixin,
):
    """Handle the write and cache refresh after the unified snippet panel."""

    _user_snippets: dict[str, str]
    _snippets_cache: dict[str, str] | None
    _pending_snippet_saves: dict[str, str]

    async def on_prompt_input_bar_snippet_pane_save_requested(
        self,
        event: object,
    ) -> None:
        """Open the save-confirmation panel for the active snippet pane."""
        from ...widgets import PromptInputBar

        if not isinstance(event, PromptInputBar.SnippetPaneSaveRequested):
            return
        self._spawn_macro_save_task(self._open_snippet_save_confirm(event))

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
            source_digest=snapshot.target.source_digest,
        )
        modal = SnippetSaveConfirmModal(state)

        def _on_confirm(choice: object | None) -> None:
            if choice == "reload":
                self._refresh_snippet_pane_digest(snapshot, disk_state)
                return
            if choice == "close":
                snapshot.bar.close_snippet_target("saved")
                return
            if choice == "save":
                expected = (
                    disk_state.source_digest
                    if disk_state.changed_on_disk
                    else snapshot.target.source_digest
                )
                self._spawn_macro_save_task(
                    self._save_confirmed_snippet_pane(
                        snapshot,
                        scope=modal.scope,
                        expected_digest=expected or None,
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

    def _reload_snippet_pane_from_disk(
        self,
        snapshot: _SnippetPaneSaveSnapshot,
        disk_state: _SnippetSaveDiskState,
    ) -> None:
        if disk_state.existing_body is None:
            self.notify(  # type: ignore[attr-defined]
                "Snippet no longer exists on disk",
                severity="warning",
            )
            return
        if not self._snippet_pane_snapshot_current(snapshot):
            self.notify(  # type: ignore[attr-defined]
                "Snippet draft changed - reload canceled",
                severity="warning",
            )
            return
        if snapshot.bar.reload_snippet_target_body(
            disk_state.existing_body,
            loaded_fingerprint=disk_state.current_fingerprint,
            source_digest=disk_state.source_digest,
        ):
            self.notify(  # type: ignore[attr-defined]
                f"Reloaded snippet '{snapshot.target.trigger}'"
            )

    def _refresh_snippet_pane_digest(
        self,
        snapshot: _SnippetPaneSaveSnapshot,
        disk_state: _SnippetSaveDiskState,
    ) -> None:
        if not self._snippet_pane_snapshot_current(snapshot):
            self.notify(  # type: ignore[attr-defined]
                "Snippet draft changed - reload canceled",
                severity="warning",
            )
            return
        if snapshot.bar.refresh_snippet_target_disk_state(
            loaded_fingerprint=disk_state.current_fingerprint,
            source_digest=disk_state.source_digest,
            exists=disk_state.existing_body is not None,
        ):
            self.notify(  # type: ignore[attr-defined]
                f"Kept draft for '{snapshot.target.trigger}' · digest refreshed"
            )

    async def _save_confirmed_snippet_pane(
        self,
        snapshot: _SnippetPaneSaveSnapshot,
        *,
        scope: str,
        expected_digest: str | None,
    ) -> None:
        def _on_digest_refreshed(
            loaded_fingerprint: SourceFingerprint | None,
            source_digest: str,
        ) -> None:
            snapshot.bar.refresh_snippet_target_disk_state(
                loaded_fingerprint=loaded_fingerprint,
                source_digest=source_digest,
            )

        success = await self.save_snippet(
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
            expected_digest=expected_digest,
            on_digest_refreshed=_on_digest_refreshed,
        )
        if success and self._snippet_pane_snapshot_current(snapshot):
            snapshot.bar.close_snippet_target("saved")

    async def _write_snippet_target(
        self,
        target: UnifiedMacroSaveResult,
        body: str,
    ) -> None:
        await self.save_snippet(
            write_path=target.path,
            read_path=target.path,
            location_path=target.location_path,
            display_path=target.display_path,
            trigger=target.name,
            body=body,
            exists=target.exists,
            scope=target.scope,
            expected_digest=target.source_digest or None,
        )

    async def save_snippet(
        self,
        *,
        write_path: str,
        read_path: str,
        location_path: str,
        display_path: str,
        trigger: str,
        body: str,
        exists: bool,
        apply_target: str | None = None,
        via_chezmoi: bool = False,
        scope: str = "global",
        expected_digest: str | None = None,
        on_digest_refreshed: Callable[[SourceFingerprint | None, str], None]
        | None = None,
    ) -> bool:
        """Write one snippet, publish it live, and offer post-write actions."""
        from sase.macro.save_state import save_last_used_location
        from sase.snippet.mutation import SnippetConflictError

        try:
            outcome = await asyncio.to_thread(
                write_snippet_sync,
                write_path,
                trigger,
                body,
                scope=scope,
                expected_digest=expected_digest,
            )
        except SnippetConflictError as exc:
            recovered = await self._recover_snippet_conflict(
                exc,
                write_path=write_path,
                read_path=read_path,
                location_path=location_path,
                display_path=display_path,
                trigger=trigger,
                body=body,
                exists=exists,
                apply_target=apply_target,
                via_chezmoi=via_chezmoi,
                scope=scope,
                on_digest_refreshed=on_digest_refreshed,
            )
            return recovered
        except Exception as exc:
            self.notify(  # type: ignore[attr-defined]
                f"Failed to save snippet: {exc}",
                severity="error",
            )
            return False

        if (
            getattr(outcome, "source_saved", False)
            and getattr(outcome, "via_chezmoi", False)
            and not getattr(outcome, "chezmoi_applied", False)
        ):
            await self._retry_snippet_chezmoi_apply(outcome)

        try:
            await asyncio.to_thread(save_last_used_location, "snippet", location_path)
        except Exception as exc:
            log.warning("Failed to remember snippet save location", exc_info=True)
            self.notify(  # type: ignore[attr-defined]
                f"Saved snippet, but failed to remember its location: {exc}",
                severity="warning",
            )

        await self._publish_saved_snippet(trigger, body)

        verb = "Saved" if exists else "Created"
        self.notify(  # type: ignore[attr-defined]
            f"{verb} snippet '{trigger}' in {display_path}"
        )
        from sase.macro.write_targets import (
            MacroWriteTarget,
            classify_written_file,
            write_target_for_written_path,
        )

        if via_chezmoi or apply_target is not None:
            post_write_target = MacroWriteTarget(
                read_path=Path(read_path).expanduser(),
                write_path=Path(write_path).expanduser(),
                apply_target=(
                    Path(apply_target).expanduser()
                    if apply_target is not None
                    else None
                ),
                via_chezmoi=via_chezmoi,
            )
        else:
            post_write_target = write_target_for_written_path(write_path)
        kind = classify_written_file(
            post_write_target.write_path,
            read_path=post_write_target.read_path,
        )
        await self._offer_post_write_actions(
            post_write_target,
            kind=kind,
            is_new=not exists,
            macro_name=trigger,
            noun="snippet",
            commit_type="snippet",
            refresh_config_on_success=True,
        )
        return True

    async def _publish_saved_snippet(self, trigger: str, template: str) -> None:
        """Publish a durable save immediately, ahead of config convergence."""
        from ...prompt_catalog import compose_pending_snippet_saves

        pending = getattr(self, "_pending_snippet_saves", None)
        if pending is None:
            pending = {}
            self._pending_snippet_saves = pending
        pending[trigger] = template
        if hasattr(self, "_prompt_catalog_generation"):
            self._prompt_catalog_generation += 1
        schedule_rebuild = getattr(self, "_schedule_prompt_catalog_rebuild", None)
        if callable(schedule_rebuild):
            schedule_rebuild(
                reason="snippet_save",
                force=True,
                config_dirty=True,
            )

        while True:
            generation = getattr(self, "_prompt_catalog_generation", None)
            catalog = getattr(self, "_prompt_catalog", None)
            base = (
                catalog.explicit_snippets
                if catalog is not None
                else self._user_snippets
            )
            base_snapshot = dict(base)
            pending_snapshot = dict(self._pending_snippet_saves)
            composed = await asyncio.to_thread(
                compose_pending_snippet_saves,
                base_snapshot,
                pending_snapshot,
            )
            if generation != getattr(self, "_prompt_catalog_generation", None):
                continue
            if pending_snapshot != self._pending_snippet_saves:
                continue
            self._snippets_cache = composed
            break

        refresh_surfaces = getattr(
            self,
            "_refresh_visible_prompt_catalog_surfaces",
            None,
        )
        if callable(refresh_surfaces):
            refresh_surfaces()

    async def _recover_snippet_conflict(
        self,
        exc: object,
        *,
        write_path: str,
        read_path: str,
        location_path: str,
        display_path: str,
        trigger: str,
        body: str,
        exists: bool,
        apply_target: str | None,
        via_chezmoi: bool,
        scope: str,
        on_digest_refreshed: Callable[[SourceFingerprint | None, str], None]
        | None = None,
    ) -> bool:
        from sase.ace.tui.modals.snippet_conflict_modal import (
            SnippetConflictModal,
            SnippetConflictState,
        )
        from sase.ace.tui.modals.snippet_scope_ux import unified_snippet_diff
        from sase.core.snipstop_facade import snipstop_content_digest
        from sase.macro.snippet_targets import load_snippet_template
        from sase.snippet.mutation import SnippetConflictError

        if not isinstance(exc, SnippetConflictError):
            return False
        disk_body: str | None = None
        try:
            disk_body = await asyncio.to_thread(
                load_snippet_template, exc.path, trigger
            )
        except Exception:
            disk_body = None
        disk_digest = exc.actual
        if not disk_digest:
            try:
                disk_digest = await asyncio.to_thread(
                    lambda: snipstop_content_digest(Path(exc.path).read_bytes())
                )
            except Exception:
                disk_digest = ""
        try:
            diff = unified_snippet_diff(
                trigger=trigger,
                draft_body=body,
                disk_body=disk_body,
                scope=scope,
                display_path=display_path or exc.path,
            )
        except Exception:
            diff = ""
        choice = await self._await_screen(
            SnippetConflictModal(
                SnippetConflictState(
                    path=exc.path,
                    trigger=trigger,
                    draft_body=body,
                    draft_scope=scope,
                    disk_body=disk_body,
                    disk_digest=disk_digest,
                    unified_diff=diff,
                )
            )
        )
        if choice == "retry" and disk_digest:
            return await self.save_snippet(
                write_path=write_path,
                read_path=read_path,
                location_path=location_path,
                display_path=display_path,
                trigger=trigger,
                body=body,
                exists=exists,
                apply_target=apply_target,
                via_chezmoi=via_chezmoi,
                scope=scope,
                expected_digest=disk_digest,
            )
        if choice == "reload":
            refreshed_fingerprint = None
            try:
                from sase.ace.tui.widgets.prompt_stack import SourceFingerprint

                refreshed_fingerprint = await asyncio.to_thread(
                    SourceFingerprint.from_path, exc.path
                )
            except OSError:
                refreshed_fingerprint = None
            if on_digest_refreshed is not None:
                on_digest_refreshed(refreshed_fingerprint, disk_digest)
            self.notify(  # type: ignore[attr-defined]
                f"Kept draft for '{trigger}' · digest refreshed",
            )
        return False

    async def _retry_snippet_chezmoi_apply(self, outcome: object) -> bool:
        from sase.ace.tui.modals.snippet_apply_retry_modal import (
            APPLY_FAILED_LABEL,
            SnippetApplyRetryModal,
        )
        from sase.core.snipstop_facade import retry_snipstop_chezmoi_apply
        from sase.snippet.models import SnippetMutationOutcome

        if (
            not isinstance(outcome, SnippetMutationOutcome)
            or outcome.apply_target is None
        ):
            return False
        self.notify(  # type: ignore[attr-defined]
            APPLY_FAILED_LABEL,
            severity="warning",
        )
        retry = await self._await_screen(
            SnippetApplyRetryModal(
                trigger=outcome.trigger,
                apply_target=outcome.apply_target,
                error=outcome.apply_error or "",
            )
        )
        if not retry:
            return False
        try:
            applied = await asyncio.to_thread(
                retry_snipstop_chezmoi_apply, outcome.apply_target
            )
        except Exception as exc:
            self.notify(  # type: ignore[attr-defined]
                f"chezmoi apply retry failed: {exc}",
                severity="error",
            )
            return False
        if applied:
            self.notify(  # type: ignore[attr-defined]
                "chezmoi apply succeeded",
            )
        return bool(applied)

    async def _await_screen(self, screen: object) -> object:
        """Push *screen* and await its dismiss value off the caller's task."""
        loop = asyncio.get_running_loop()
        future: asyncio.Future[object] = loop.create_future()

        def _on_result(result: object) -> None:
            if not future.done():
                future.set_result(result)

        self.push_screen(screen, _on_result)  # type: ignore[attr-defined]
        return await future


def existing_snippet_names(config_path: str) -> set[str]:
    """Return the snippet triggers defined in *config_path* only."""
    from sase.macro.snippet_targets import existing_snippet_names as load_names

    return load_names(config_path)


def write_snippet_sync(
    config_path: str,
    name: str,
    body: str,
    *,
    scope: str = "global",
    expected_digest: str | None = None,
) -> object:
    from sase.snippet.mutation import upsert_snippet_at_path

    writable = scope if scope in {"global", "sase"} else "global"
    return upsert_snippet_at_path(
        config_path,
        name,
        body,
        scope=writable,  # type: ignore[arg-type]
        force=True,
        expected_digest=expected_digest,
    )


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
) -> tuple[_SnippetSaveDiskState, str | None]:
    from sase.ace.tui.widgets.prompt_stack import SourceFingerprint
    from sase.macro.snippet_targets import load_snippet_template

    try:
        existing_body = load_snippet_template(target.write_path, target.trigger)
    except Exception:
        existing_body = None

    current_signature = SourceFingerprint.stat_signature(target.write_path)
    loaded_signature = (
        None
        if target.loaded_fingerprint is None
        else (target.loaded_fingerprint.mtime_ns, target.loaded_fingerprint.size)
    )
    changed_on_disk = current_signature != loaded_signature
    try:
        current_fingerprint = SourceFingerprint.from_path(target.write_path)
    except OSError:
        current_fingerprint = None
    source_digest = ""
    try:
        from sase.core.snipstop_facade import snipstop_content_digest

        source_digest = snipstop_content_digest(Path(target.write_path).read_bytes())
    except Exception:
        source_digest = ""
    disk_state = _SnippetSaveDiskState(
        existing_body=existing_body,
        changed_on_disk=changed_on_disk,
        current_fingerprint=current_fingerprint,
        source_digest=source_digest,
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


__all__ = [
    "PromptBarSaveSnippetMixin",
    "existing_snippet_names",
    "write_snippet_sync",
]
