"""Shared fixtures for Snippets panel action tests."""

from __future__ import annotations

import threading
from typing import Any

from textual.app import App, ComposeResult
from textual.widgets import Static

from sase.ace.tui.actions.proc_actions import TrackedProcCompletion, TrackedProcResult
from sase.ace.tui.modals.snippets_panel import SnippetsPanel
from sase.ace.tui.snippets_panel_catalog import SnippetDestination, SnippetProjectRef
from sase.snippet.models import SnippetMutationOutcome
from tests.ace.tui.modals.snippets_panel_test_helpers import project_snapshot


class ActionsApp(App[None]):
    def __init__(self, panel: SnippetsPanel) -> None:
        super().__init__()
        self.panel = panel
        self.session_calls: list[str] = []
        self.notifications: list[tuple[str, str]] = []
        self.invalidated: list[str] = []
        self.refreshed_surfaces = 0
        self._pending_snippet_saves: dict[str, str] = {}
        self._snippets_cache: dict[str, str] = {}

    def compose(self) -> ComposeResult:
        yield Static("host")

    def on_mount(self) -> None:
        self.push_screen(self.panel)

    def notify(
        self, message: str, *, severity: str = "information", **kwargs: Any
    ) -> None:
        self.notifications.append((message, severity))

    def _request_prompt_catalog_config_refresh(self, *, reason: str) -> None:
        self.invalidated.append(reason)

    def _refresh_visible_prompt_catalog_surfaces(self) -> None:
        self.refreshed_surfaces += 1

    def _push_post_write_actions(self, *args: Any, **kwargs: Any) -> None:
        return None

    def _submit_session_worker(
        self,
        proc_type: str,
        body: Any,
        *,
        on_complete: Any = None,
        **kwargs: Any,
    ) -> object:
        self.session_calls.append(proc_type)
        box: dict[str, TrackedProcResult[Any]] = {}

        def run() -> None:
            box["result"] = body()

        thread = threading.Thread(target=run)
        thread.start()
        thread.join()
        result = box["result"]
        if on_complete is not None:
            on_complete(
                TrackedProcCompletion(
                    proc_info=None,  # type: ignore[arg-type]
                    success=result.success,
                    message=result.message,
                    output="",
                    payload=result.payload,
                    error=result.error,
                )
            )
        return object()


def _destination(path: str = "/tmp/sase.yml") -> SnippetDestination:
    return SnippetDestination(
        label="Project",
        path=path,
        display_path=path,
        digest="abc",
        selectable=True,
    )


def snapshot_with_dest(
    ref: SnippetProjectRef,
    entries: tuple[Any, ...],
) -> Any:
    return project_snapshot(
        ref,
        entries,
        destinations=(_destination(),),
        default_destination_path="/tmp/sase.yml",
    )


def outcome(
    trigger: str,
    *,
    template: str = "body$0",
    action: str = "created",
    restore_command: str = "sase snippet add todo 'body$0'",
    via_chezmoi: bool = False,
    apply_target: str | None = None,
    chezmoi_applied: bool = False,
    source_saved: bool = True,
    apply_error: str | None = None,
    content_digest: str = "abc",
) -> SnippetMutationOutcome:
    return SnippetMutationOutcome(
        project_name="sase",
        trigger=trigger,
        template=template,
        action=action,  # type: ignore[arg-type]
        read_path="/tmp/sase.yml",
        write_path="/tmp/sase.yml",
        apply_target=apply_target,
        source_kind="project",
        via_chezmoi=via_chezmoi,
        restore_command=restore_command,
        affected_backlinks=(),
        revealed=None,
        removed_paths=("/tmp/sase.yml",) if action == "deleted" else (),
        dry_run=False,
        content_digest=content_digest,
        created=action == "created",
        source_saved=source_saved,
        chezmoi_applied=chezmoi_applied,
        apply_error=apply_error,
    )
