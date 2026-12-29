"""Preview, confirm and follow a planned restart without leaving the TUI."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, cast

from rich.markup import escape
from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

from sase.reboot.operation_models import Choice, Outcome, RebootResult, Step
from sase.reboot.presentation import question_choice_map
from sase.reboot.preview import preview_reboot
from sase.reboot.preview_models import RebootPreview, reboot_host

from ._reboot_session import PendingQuestion, RebootSession, TerminalHandoff, Update
from ._reboot_view import Checklist, close_keys, preview_text, result_text
from .duration_choice_modal import DurationChoice, DurationChoiceModal

if TYPE_CHECKING:
    from ..app import AceApp

_log = logging.getLogger(__name__)


class _RebootWaitModal(DurationChoiceModal[int, None]):
    """Selecting one of the four limits also confirms the reboot."""

    def __init__(self, host: str) -> None:
        super().__init__(
            title=f"Reboot {escape(host)} — let agents finish for up to",
            choices=[
                DurationChoice("1", "10 minutes", 600),
                DurationChoice("2", "30 minutes", 1800),
                DurationChoice("3", "1 hour", 3600),
                DurationChoice("4", "2 hours", 7200),
            ],
            parse_custom=None,
            custom_placeholder="",
            cancel_result=None,
            id_prefix="reboot-wait",
        )


class RebootModal(ModalScreen[None]):
    """Nothing starts until y or an explicit wait duration."""

    AUTO_FOCUS = ""
    DEFAULT_CSS = """
    RebootModal { align: center middle; }
    RebootModal #reboot-box {
        width: 78;
        max-width: 95%;
        height: auto;
        max-height: 95%;
        border: round $primary;
        border-title-color: $accent;
        border-title-style: bold;
        background: $surface;
        padding: 1 2;
    }
    RebootModal #reboot-scroll { height: auto; max-height: 60vh; }
    RebootModal #reboot-keys { height: auto; margin-top: 1; }
    """

    def __init__(self) -> None:
        super().__init__()
        self._preview: RebootPreview | None = None
        self._session: RebootSession | None = None
        self._checklist = Checklist()
        self._pending: PendingQuestion | None = None
        self._result: RebootResult | None = None

    def compose(self) -> ComposeResult:
        with Vertical(id="reboot-box") as box:
            box.border_title = f"Reboot {escape(reboot_host())}"
            with VerticalScroll(id="reboot-scroll"):
                yield Static("Looking at local work…", id="reboot-body")
            yield Static("esc Cancel", id="reboot-keys")

    def on_mount(self) -> None:
        self.run_worker(self._load_preview())

    async def _load_preview(self) -> None:
        try:
            preview = await asyncio.to_thread(preview_reboot)
        except Exception:
            _log.exception("Cannot preview the reboot")
            preview = RebootPreview(
                reboot_host(), None, ("Cannot inspect local work. Try again.",)
            )
        if self.is_mounted:
            self._preview = preview
            box = self.query_one("#reboot-box")
            box.border_title = f"Reboot {escape(preview.host)}"
            self._display(*preview_text(preview))

    def _display(self, body: Text, keys: Text) -> None:
        self.query_one("#reboot-body", Static).update(body)
        self.query_one("#reboot-keys", Static).update(keys)

    def on_key(self, event: events.Key) -> None:
        event.prevent_default()
        event.stop()
        key = event.key
        registry = getattr(self.app, "_keymap_registry", None)
        quit_keys = {"q", "Q", "ctrl+q", "ctrl+c", "escape"}
        if registry is not None:
            quit_keys.update((registry.app.quit, registry.app.stop_axe_and_quit))
        if key in quit_keys:
            if self._session:
                self.cancel_reboot()
            else:
                self.dismiss()
            return
        if key in {"up", "down", "pageup", "pagedown", "home", "end"}:
            scroll = self.query_one(VerticalScroll)
            actions = {
                "up": scroll.scroll_up,
                "down": scroll.scroll_down,
                "pageup": scroll.scroll_page_up,
                "pagedown": scroll.scroll_page_down,
                "home": scroll.scroll_home,
                "end": scroll.scroll_end,
            }
            actions[key](animate=False)
            return
        if self._pending:
            choice = question_choice_map(self._pending.question).get(key.lower())
            if choice is Choice.CANCEL:
                self.cancel_reboot()
            elif choice is not None:
                self._pending.answers.put(choice)
                self._pending = None
                self._render_progress()
            return
        preview = self._preview
        if self._session or self._result or preview is None or preview.problems:
            return
        if key == "y":
            self._start(0)
        elif key == "w" and any(row.group == "pause" for row in preview.rows):
            self.app.push_screen(_RebootWaitModal(preview.host), self._start)

    def _start(self, seconds: int | None) -> None:
        if seconds is None or self._session or self._result:
            return
        preview = self._preview
        if not self.is_current or preview is None or preview.problems:
            return
        app = cast("AceApp", self.app)
        if app.active_reboot is not None:
            return
        app.active_reboot = self
        session = self._session = RebootSession(
            lambda item: self.call_later(self._receive, item)
        )
        self.query_one(VerticalScroll).scroll_home(animate=False)
        self._display(Text("Saving prompt draft…"), Text("esc Cancel"))
        self.run_worker(self._prepare(session, preview, seconds))

    async def _prepare(
        self, session: RebootSession, preview: RebootPreview, seconds: int
    ) -> None:
        try:
            await cast("AceApp", self.app).stash_reboot_draft()
        except Exception:
            _log.exception("Failed to stash prompt draft before reboot")
            self._finish(
                RebootResult(
                    Outcome.FAILED,
                    "Failed to stash prompt draft — staying so no text is lost",
                )
            )
            return
        if session.canceled() or not self.is_current:
            self._finish(RebootResult(Outcome.CANCELED, "You called it off."))
            return
        self._render_progress()
        try:
            session.start(preview, seconds)
        except RuntimeError:
            self._finish(
                RebootResult(Outcome.FAILED, "Cannot start the reboot worker.")
            )

    def _receive(self, update: Update) -> None:
        session = self._session
        if not session:
            return
        if isinstance(update, TerminalHandoff):
            update.suspend(self.app, session.cancel)
            return
        if isinstance(update, RebootResult):
            self._finish(update)
            return
        if isinstance(update, Step):
            self._checklist.advance(update)
        else:
            self._pending = update
            self.query_one(VerticalScroll).scroll_home(animate=False)
        self._render_progress()

    def _render_progress(self) -> None:
        if self._session:
            question = self._pending.question if self._pending else None
            self._display(*self._checklist.render(question, self._session.canceled()))

    def cancel_reboot(self) -> None:
        """Cancel in place. After the order the engine ignores quit and cancel."""
        if self._session:
            self._session.cancel()
            self._pending = None
            self._render_progress()

    def _finish(self, result: RebootResult) -> None:
        self._result = result
        self._pending = None
        self._session = None
        cast("AceApp", self.app).active_reboot = None
        self.query_one(VerticalScroll).scroll_home(animate=False)
        self._display(result_text(result), close_keys())
        if result.restart_id and result.rollback and result.settled:
            # It is all said here. The Agents tab need not repeat it.
            cast("AceApp", self.app).acknowledge_reboot(result.restart_id)

    async def on_unmount(self) -> None:
        if session := self._session:
            session.cancel()
            if session.thread and session.thread.is_alive():
                await asyncio.to_thread(session.thread.join, 3.0)
            cast("AceApp", self.app).active_reboot = None
