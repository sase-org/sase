"""Write-side helpers for prompt-bar snippet saves."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import hashlib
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
    from sase.snippet.models import SnippetMutationOutcome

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
    source_scope: str | None = None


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
                self._spawn_macro_save_task(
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
                self._spawn_macro_save_task(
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
            scope_overridden=scope_overridden,
            original_scope=original_scope,
            expected_digest=expected_digest,
            on_digest_refreshed=_on_digest_refreshed,
        )
        if success and self._snippet_pane_snapshot_current(snapshot):
            snapshot.bar.close_snippet_target("saved")

    async def _write_snippet_target(
        self,
        target: UnifiedMacroSaveResult,
        body: str,
        *,
        origin_bar: PromptInputBar | None = None,
        origin_pane_id: str = "",
    ) -> None:
        def _on_conflict_reload(
            disk_body: str | None,
            fingerprint: SourceFingerprint | None,
            digest: str,
            source_scope: str | None,
        ) -> bool:
            if origin_bar is None:
                return False
            from pathlib import Path

            from ...modals.snippet_name_modal import SnippetNameResult
            from sase.macro.snippet_targets import SnippetSaveTarget

            read_path = target.read_path or target.path
            save_target = SnippetSaveTarget(
                read_path=Path(read_path),
                write_path=Path(target.path),
                apply_target=(
                    None if target.apply_target is None else Path(target.apply_target)
                ),
                via_chezmoi=target.via_chezmoi,
                display_path=target.display_path,
                source="configured",
                fallback_reason=None,
            )
            result = SnippetNameResult(
                trigger=target.name,
                target=save_target,
                exists=disk_body is not None,
                existing_body=disk_body,
                derived_from=None,
                scope=target.scope,
                scope_overridden=target.scope_overridden,
                source_scope=source_scope,
            )
            return origin_bar.open_snippet_target_pane(
                result,
                origin_pane_id=origin_pane_id,
                destination_exists=disk_body is not None,
                loaded_fingerprint=fingerprint,
                source_digest=digest,
                draft_body=body,
            )

        await self.save_snippet(
            write_path=target.path,
            read_path=target.read_path or target.path,
            location_path=target.location_path,
            display_path=target.display_path,
            trigger=target.name,
            body=body,
            exists=target.exists,
            apply_target=target.apply_target,
            via_chezmoi=target.via_chezmoi,
            scope=target.scope,
            scope_overridden=target.scope_overridden,
            expected_digest=target.source_digest or None,
            original_scope=target.original_scope,
            on_conflict_reload=(
                _on_conflict_reload if origin_bar is not None else None
            ),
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
        scope_overridden: bool = False,
        original_scope: str | None = None,
        expected_digest: str | None = None,
        on_digest_refreshed: Callable[
            [SourceFingerprint | None, str, str | None], bool | None
        ]
        | None = None,
        on_conflict_reload: Callable[
            [str | None, SourceFingerprint | None, str, str | None], bool | None
        ]
        | None = None,
    ) -> bool:
        """Write one snippet, publish it live, and offer post-write actions."""
        from sase.macro.save_state import save_last_used_location
        from sase.snippet.mutation import SnippetConflictError

        try:
            outcome = await asyncio.to_thread(
                write_snippet_sync,
                read_path,
                trigger,
                body,
                scope=scope,
                expected_digest=expected_digest,
                expected_write_path=write_path,
                expected_apply_target=apply_target,
                expected_via_chezmoi=via_chezmoi,
                original_scope=original_scope,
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
                scope_overridden=scope_overridden,
                original_scope=original_scope,
                on_digest_refreshed=on_digest_refreshed,
                on_conflict_reload=on_conflict_reload,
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

        outcome_read_path = str(getattr(outcome, "read_path", read_path))
        outcome_write_path = str(getattr(outcome, "write_path", write_path))
        outcome_apply_target = getattr(outcome, "apply_target", apply_target)
        outcome_via_chezmoi = bool(getattr(outcome, "via_chezmoi", via_chezmoi))
        if outcome_via_chezmoi or outcome_apply_target is not None:
            post_write_target = MacroWriteTarget(
                read_path=Path(outcome_read_path).expanduser(),
                write_path=Path(outcome_write_path).expanduser(),
                apply_target=(
                    Path(outcome_apply_target).expanduser()
                    if outcome_apply_target is not None
                    else None
                ),
                via_chezmoi=outcome_via_chezmoi,
            )
        else:
            post_write_target = write_target_for_written_path(outcome_write_path)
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
        scope_overridden: bool = False,
        original_scope: str | None = None,
        on_digest_refreshed: Callable[
            [SourceFingerprint | None, str, str | None], bool | None
        ]
        | None = None,
        on_conflict_reload: Callable[
            [str | None, SourceFingerprint | None, str, str | None], bool | None
        ]
        | None = None,
    ) -> bool:
        from sase.ace.tui.modals.snippet_conflict_modal import (
            SnippetConflictModal,
            SnippetConflictState,
        )
        from sase.ace.tui.modals.snippet_scope_ux import unified_snippet_diff
        from sase.snippet.mutation import SnippetConflictError

        if not isinstance(exc, SnippetConflictError):
            return False
        try:
            disk_state = await asyncio.to_thread(
                read_snippet_disk_snapshot, write_path, trigger
            )
        except Exception:
            disk_state = _SnippetSaveDiskState(
                existing_body=None,
                changed_on_disk=True,
                current_fingerprint=None,
                source_digest="",
            )
        disk_body = disk_state.existing_body
        disk_digest = disk_state.source_digest or exc.actual
        try:
            diff = unified_snippet_diff(
                trigger=trigger,
                draft_body=body,
                disk_body=disk_body,
                scope=scope,
                display_path=display_path or write_path,
            )
        except Exception:
            diff = ""
        choice = await self._await_screen(
            SnippetConflictModal(
                SnippetConflictState(
                    path=write_path,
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
                scope_overridden=scope_overridden,
                original_scope=original_scope,
                expected_digest=disk_digest,
                on_digest_refreshed=on_digest_refreshed,
                on_conflict_reload=on_conflict_reload,
            )
        if choice == "reload":
            try:
                refreshed = await asyncio.to_thread(
                    read_snippet_disk_snapshot, write_path, trigger
                )
            except Exception as err:
                self.notify(  # type: ignore[attr-defined]
                    f"Could not refresh snippet digest: {err}",
                    severity="error",
                )
                return False
            applied = False
            if on_conflict_reload is not None:
                applied = bool(
                    on_conflict_reload(
                        refreshed.existing_body,
                        refreshed.current_fingerprint,
                        refreshed.source_digest,
                        refreshed.source_scope,
                    )
                )
            if on_digest_refreshed is not None:
                applied = (
                    bool(
                        on_digest_refreshed(
                            refreshed.current_fingerprint,
                            refreshed.source_digest,
                            refreshed.source_scope,
                        )
                    )
                    or applied
                )
            if applied:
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
    expected_write_path: str | None = None,
    expected_apply_target: str | None = None,
    expected_via_chezmoi: bool | None = None,
    original_scope: str | None = None,
) -> SnippetMutationOutcome:
    from sase.core.snipstop_facade import snipstop_content_digest
    from sase.macro.snippet_targets import resolve_snippet_save_target
    from sase.snippet.models import SnippetMutationOutcome
    from sase.snippet.mutation import add_snippet, move_snippet, update_snippet

    writable = scope if scope in {"global", "sase"} else "global"
    selected = resolve_snippet_save_target(config_path)
    if selected.fallback_reason is not None:
        raise ValueError(f"invalid snippet destination: {selected.fallback_reason}")
    physical_path = str(selected.write_path)
    if expected_write_path is not None and not _same_physical_path(
        physical_path, expected_write_path
    ):
        raise ValueError("selected snippet destination changed; reopen the save panel")
    selected_apply = (
        None if selected.apply_target is None else str(selected.apply_target)
    )
    if expected_write_path is not None:
        apply_matches = (selected_apply is None) == (expected_apply_target is None)
        if selected_apply is not None and expected_apply_target is not None:
            apply_matches = _same_physical_path(selected_apply, expected_apply_target)
        if not apply_matches:
            raise ValueError(
                "selected snippet apply target changed; reopen the save panel"
            )
    if (
        expected_via_chezmoi is not None
        and selected.via_chezmoi != expected_via_chezmoi
    ):
        raise ValueError("selected snippet write mode changed; reopen the save panel")
    if not expected_digest:
        try:
            current_bytes = Path(physical_path).read_bytes()
        except FileNotFoundError:
            current_bytes = b""
        expected_digest = snipstop_content_digest(current_bytes)

    if original_scope in {"global", "sase"} and original_scope != writable:
        moved = move_snippet(
            None,
            name,
            from_scope=original_scope,  # type: ignore[arg-type]
            to_scope=writable,  # type: ignore[arg-type]
            target=config_path,
            force=False,
            expected_digest=expected_digest,
        )
        if moved.template == body:
            return moved
        return update_snippet(
            None,
            name,
            body,
            scope=writable,  # type: ignore[arg-type]
            target=config_path,
            expected_digest=moved.content_digest,
        )

    return add_snippet(
        None,
        name,
        body,
        scope=writable,  # type: ignore[arg-type]
        target=config_path,
        force=True,
        expected_digest=expected_digest,
    )


def _same_physical_path(left: str, right: str) -> bool:
    return Path(left).expanduser().resolve(strict=False) == Path(
        right
    ).expanduser().resolve(strict=False)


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
    disk_state = _SnippetSaveDiskState(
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


def read_snippet_disk_snapshot(path: str | Path, trigger: str) -> _SnippetSaveDiskState:
    """Read a stable file digest, fingerprint, body, and scope as one snapshot."""
    from sase.ace.tui.widgets.prompt_stack import SourceFingerprint
    from sase.core.snipstop_facade import snipstop_content_digest
    from sase.core.snippet_catalog_facade import load_snipstop_catalog

    file_path = Path(path).expanduser()
    for _attempt in range(3):
        try:
            before_stat = file_path.stat()
            before_bytes = file_path.read_bytes()
        except FileNotFoundError:
            try:
                file_path.stat()
            except FileNotFoundError:
                return _SnippetSaveDiskState(
                    existing_body=None,
                    changed_on_disk=True,
                    current_fingerprint=None,
                    source_digest=snipstop_content_digest(b""),
                )
            continue

        catalog = load_snipstop_catalog(config_path=file_path)
        entry = next(
            (
                candidate
                for candidate in catalog.entries
                if candidate.trigger == trigger
            ),
            None,
        )
        try:
            after_bytes = file_path.read_bytes()
            after_stat = file_path.stat()
        except OSError:
            continue
        if before_bytes != after_bytes or (
            before_stat.st_mtime_ns,
            before_stat.st_size,
        ) != (after_stat.st_mtime_ns, after_stat.st_size):
            continue
        return _SnippetSaveDiskState(
            existing_body=None if entry is None else entry.raw_template,
            changed_on_disk=False,
            current_fingerprint=SourceFingerprint(
                mtime_ns=after_stat.st_mtime_ns,
                size=after_stat.st_size,
                content_hash=hashlib.sha256(after_bytes).hexdigest(),
            ),
            source_digest=snipstop_content_digest(after_bytes),
            source_scope=None if entry is None else entry.scope,
        )
    raise OSError(f"{file_path} changed while reading snippet save state")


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
