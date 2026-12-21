"""Snippet save execution for the prompt bar."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from ._prompt_bar_save_macro_snippets_io import (
    SnippetSaveDiskState,
    read_snippet_disk_snapshot,
    write_snippet_sync,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from sase.ace.tui.modals.unified_macro_save_modal import (
        UnifiedMacroSaveResult,
    )
    from sase.ace.tui.widgets import PromptInputBar
    from sase.ace.tui.widgets.prompt_stack import SourceFingerprint

log = logging.getLogger(__name__)


class PromptBarSaveSnippetSaveMixin:
    """Write one snippet, publish it live, and offer post-write actions."""

    _user_snippets: dict[str, str]
    _snippets_cache: dict[str, str] | None
    _pending_snippet_saves: dict[str, str]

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
        await self._offer_post_write_actions(  # type: ignore[attr-defined]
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
            disk_state = SnippetSaveDiskState(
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


__all__ = ["PromptBarSaveSnippetSaveMixin"]
