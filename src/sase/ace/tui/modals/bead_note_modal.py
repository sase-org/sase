"""Append-only bead note modal with @-attachment authoring UX."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from textual import events, on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal
from textual.content import Content
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Label, TextArea

from ..keymaps import (
    KeymapRegistry,
    build_bead_note_bindings,
    key_display_name,
    load_keymap_registry,
)

if TYPE_CHECKING:
    from sase.bead.changes.interrupt import InterruptChoice

_logger = logging.getLogger(__name__)

#: Left-context characters where ``@`` starts a reference. Mirrors the core
#: grammar's boundary set (whitespace, quotes, brackets, ``,``/``=``) plus
#: ``<``.
_ATTACHMENT_LEFT_CONTEXT = frozenset(" \t\r\n\"'([{,=<")

_COMPLETION_CANDIDATE_LIMIT = 50
_COMPLETION_SCAN_LIMIT = 500


def _attachment_trigger_at(line_before_cursor: str) -> tuple[int, str, bool] | None:
    """Return ``(at_column, query, quoted)`` for an ``@``-path trigger.

    Scans the current line up to the cursor for the last significant ``@``.
    A ``@@`` escape is skipped (the next character is never a boundary), a
    ``@attachment:`` reuse token and ``@kind:arg`` citations stay literal,
    and unquoted queries must not contain whitespace. Returns ``None`` when
    no trigger is present.
    """
    text = line_before_cursor
    index = len(text)
    while True:
        at = text.rfind("@", 0, index)
        if at < 0:
            return None
        # ``@@`` collapses to a literal ``@``: the escaped char is not a
        # boundary, so keep scanning left past the pair.
        if at > 0 and text[at - 1] == "@":
            index = at - 1
            continue
        if at > 0 and text[at - 1] not in _ATTACHMENT_LEFT_CONTEXT:
            index = at
            continue
        rest = text[at + 1 :]
        quoted = rest.startswith('"')
        query = rest[1:] if quoted else rest
        if query.startswith("@") or query.startswith("attachment:"):
            return None
        if ":" in query:
            head, _, _tail = query.partition(":")
            if "/" not in head and not head.startswith("~"):
                return None
        if not quoted and any(char in query for char in (" ", "\t", "\r")):
            return None
        return at, query, quoted


def _complete_attachment_prefix(
    query: str,
    cwd: Path | str,
    *,
    limit: int = _COMPLETION_CANDIDATE_LIMIT,
) -> list[str]:
    """List filesystem completions for an ``@``-path *query*.

    Read-only keystroke path: one bounded directory listing, no subprocess,
    no provider resolution, no locks. Directories carry a trailing ``/``.
    """
    base_dir = Path(cwd) if not isinstance(cwd, Path) else cwd
    expanded = os.path.expanduser(query) if query.startswith("~") else query
    if "/" in expanded:
        dir_part, _, base = expanded.rpartition("/")
        search: Path = (
            base_dir / dir_part if not os.path.isabs(dir_part) else Path(dir_part)
        )
    else:
        base = expanded
        search = base_dir
    try:
        entries = list(os.scandir(search))[:_COMPLETION_SCAN_LIMIT]
    except OSError:
        return []
    candidates: list[str] = []
    for entry in entries:
        name = entry.name
        if not name.startswith(base):
            continue
        if name.startswith(".") and not base.startswith("."):
            continue
        try:
            suffix = "/" if entry.is_dir(follow_symlinks=True) else ""
        except OSError:
            suffix = ""
        candidates.append(f"{name}{suffix}")
    candidates.sort(key=lambda value: (not value.endswith("/"), value.lower()))
    return candidates[:limit]


def _longest_common_prefix(candidates: list[str]) -> str:
    """Return the longest common prefix of *candidates* ("" when empty)."""
    if not candidates:
        return ""
    return os.path.commonprefix(candidates)


def _quote_attachment_path(path: str) -> str:
    """Quote *path* for an ``@`` reference, escaping ``\\`` and ``"``."""
    escaped = path.replace("\\", "\\\\").replace('"', '\\"')
    return f'@"{escaped}"'


def _format_pasted_path_for_note(
    pasted: str,
    cwd: Path | str | None = None,
) -> str | None:
    """Format a pasted drag-and-drop path as an ``@"<path>"`` reference.

    Returns the quoted reference when *pasted* is a single line naming an
    existing regular file, else ``None`` so the paste lands verbatim. A
    relative path resolves against *cwd* and needs one.
    """
    stripped = pasted.strip()
    if not stripped or "\n" in stripped or "\r" in stripped:
        return None
    candidate = stripped
    if (
        len(candidate) >= 2
        and candidate[0] == candidate[-1]
        and candidate[0] in {"'", '"'}
    ):
        candidate = candidate[1:-1]
    if not candidate:
        return None
    path = Path(os.path.expanduser(candidate))
    if not path.is_absolute():
        if cwd is None:
            return None
        path = Path(cwd) / path
    try:
        if not path.is_file():
            return None
    except OSError:
        return None
    return _quote_attachment_path(candidate)


class _BeadNoteTextArea(TextArea):
    """Note editor with ``@``-path completion and paste-to-attach."""

    def __init__(
        self,
        *args: Any,
        cwd: Path | None = None,
        hint: Callable[[str], None] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self.attachment_cwd = cwd
        """Where relative paths start, or ``None`` while that is not known."""
        self._attachment_hint = hint

    def _current_line_before_cursor(self) -> tuple[int, int, str]:
        row, col = self.cursor_location
        try:
            line = self.text.split("\n")[row]
        except IndexError:
            return row, col, ""
        return row, col, line[: max(0, col)]

    async def _on_paste(self, event: events.Paste) -> None:
        formatted = _format_pasted_path_for_note(event.text, self.attachment_cwd)
        if formatted is not None:
            if result := self._replace_via_keyboard(formatted, *self.selection):
                self.move_cursor(result.end_location)
                self.focus()
            return
        await super()._on_paste(event)

    def action_paste(self) -> None:
        clipboard = self.app.clipboard
        formatted = _format_pasted_path_for_note(clipboard, self.attachment_cwd)
        if formatted is not None:
            if result := self._replace_via_keyboard(formatted, *self.selection):
                self.move_cursor(result.end_location)
            return
        super().action_paste()

    async def on_key(self, event: events.Key) -> None:
        if event.key == "tab" and self._try_complete_attachment():
            event.prevent_default()
            event.stop()
            return
        # Anything else (including a Tab with no trigger) keeps TextArea's
        # default behavior such as indentation.

    def _try_complete_attachment(self) -> bool:
        row, col, before = self._current_line_before_cursor()
        trigger = _attachment_trigger_at(before)
        if trigger is None:
            return False
        at, query, quoted = trigger
        if self.attachment_cwd is None:
            self._show_hint("Still finding the project's files. Try again in a moment.")
            return True
        candidates = _complete_attachment_prefix(query, self.attachment_cwd)
        if not candidates:
            self._show_hint("No matching paths")
            return True
        if len(candidates) == 1:
            self._apply_completion(row, at, col, query, quoted, candidates[0])
            return True
        common = _longest_common_prefix(candidates)
        base_len = len(query.rpartition("/")[2] if "/" in query else query)
        if len(common) > base_len:
            self._apply_completion(row, at, col, query, quoted, common)
            return True
        self._show_hint(f"{len(candidates)} matches — keep typing")
        return True

    def _apply_completion(
        self,
        row: int,
        at: int,
        col: int,
        query: str,
        quoted: bool,
        completion: str,
    ) -> None:
        start_col = at + 1 + (1 if quoted else 0)
        if "/" in query:
            _dir_part, _, _base = query.rpartition("/")
            start_col += len(query) - len(_base)
        is_dir = completion.endswith("/")
        if quoted:
            replacement = completion + ("" if is_dir else '"')
        elif " " in completion or "\t" in completion:
            replacement = f'"{completion.rstrip("/")}"'
            if is_dir:
                replacement = f'"{completion}"'
        else:
            replacement = completion
        if result := self._replace_via_keyboard(
            replacement, (row, start_col), (row, col)
        ):
            self.move_cursor(result.end_location)
        self._show_hint("")

    def _show_hint(self, message: str) -> None:
        if self._attachment_hint is not None:
            self._attachment_hint(message)


def _with_key(text: str, key: str) -> str:
    """Return *text* with the display name of the *key* that changes it, if any."""
    return f"{text}  {key}" if key else text


AUDIENCE_MODES: tuple[str, ...] = ("auto", "private", "public")
"""Cycle order for the add-note audience toggle (auto → private → public)."""


@dataclass(frozen=True)
class BeadNoteDraft:
    """What was typed when the dialog closed without saving."""

    text: str
    audience_requested: str = "auto"


class BeadNoteResult:
    """Dismissal payload for the add-note modal: the text and what to do with it.

    *interrupt* is the ID of the monitor to stop once the note is saved.
    """

    def __init__(
        self,
        text: str,
        audience_requested: str = "auto",
        *,
        interrupt: str | None = None,
    ) -> None:
        self.text = text
        self.interrupt = interrupt
        self.audience_requested = (
            audience_requested if audience_requested in AUDIENCE_MODES else "auto"
        )

    def __eq__(self, other: Any) -> bool:
        if isinstance(other, BeadNoteResult):
            return (
                self.text == other.text
                and self.audience_requested == other.audience_requested
                and self.interrupt == other.interrupt
            )
        return NotImplemented

    def __repr__(self) -> str:
        return (
            f"BeadNoteResult(text={self.text!r}, "
            f"audience_requested={self.audience_requested!r}, "
            f"interrupt={self.interrupt!r})"
        )


class BeadNoteModal(ModalScreen[BeadNoteResult | BeadNoteDraft | None]):
    """Collect one non-empty note without exposing replacement semantics.

    The dialog opens at once and looks things up while the person types.
    Closing it without saving hands the text back as a :class:`BeadNoteDraft`.
    """

    FOOTPRINT_SCOPE = "bead_note"

    BINDINGS = [("escape", "cancel", "Cancel"), ("ctrl+s", "save", "Add note")]

    def __init__(
        self,
        bead_id: str,
        initial_value: str = "",
        error: str | None = None,
        *,
        audience_requested: str = "auto",
        show_audience_toggle: bool = True,
        find_bead: Callable[[], Path] | None = None,
        find_interrupt: Callable[[], InterruptChoice | None] | None = None,
        interrupt_requested: str | None = None,
        keymaps: KeymapRegistry | None = None,
    ) -> None:
        """Ask for one note on *bead_id*.

        *find_bead* returns the directory that relative attachment paths start
        from, or raises with a message for the person when there is no such bead
        to write to. *find_interrupt* then returns the monitor the bead's agent
        is waiting on, or ``None`` when there is nothing to stop. Both may be
        slow, so they run in a thread. *interrupt_requested* is the ID of the
        monitor that was chosen before the dialog reopened.
        """
        super().__init__()
        self.bead_id = bead_id
        self.initial_value = initial_value
        self.initial_error = error
        self.audience_requested = (
            audience_requested if audience_requested in AUDIENCE_MODES else "auto"
        )
        # The add-note modal always offers the audience toggle.
        self.show_audience_toggle = bool(show_audience_toggle)
        self.find_bead = find_bead
        self.find_interrupt = find_interrupt
        self._finding_bead = find_bead is not None
        self._missing_bead: str | None = None
        self._interrupt_choice: InterruptChoice | None = None
        # A choice made earlier counts only once its monitor was found again.
        self._unchecked_interrupt = interrupt_requested if find_interrupt else None
        self._save_when_ready = False
        self._bind_configured_keys(keymaps or load_keymap_registry({}))

    def _bind_configured_keys(self, keymaps: KeymapRegistry) -> None:
        """Bind the configured keys here: a modal hides the app's own bindings."""
        self._interrupt_key = key_display_name(keymaps.bead_note.toggle_interrupt)
        audience_key = keymaps.app.beads_toggle_note_audience
        self._audience_key = key_display_name(audience_key)
        bindings = build_bead_note_bindings(keymaps.bead_note)
        if self._audience_key:
            bindings.append(Binding(audience_key, "toggle_audience", show=False))
        for binding in bindings:
            self._bindings.bind(
                binding.key, binding.action, binding.description, show=False
            )

    def compose(self) -> ComposeResult:
        with Container(id="bead-note-container", classes="bead-modal-container small"):
            yield Label(f"Add note · {self.bead_id}", classes="bead-modal-title")
            yield _BeadNoteTextArea(
                self.initial_value,
                id="bead-note-text",
                cwd=None if self._finding_bead else Path.cwd(),
                hint=self._on_completion_hint,
            )
            yield Label(
                self._hint_text(),
                id="bead-note-hint",
                classes="bead-modal-hint",
            )
            yield Label(
                self._audience_text(),
                id="bead-note-audience",
                classes="bead-modal-hint",
            )
            yield Checkbox(id="bead-note-interrupt", compact=True)
            yield Label(
                self.initial_error or "",
                id="bead-note-error",
                classes="bead-modal-error",
                # It can quote the note, a path or a command.
                markup=False,
            )
            with Horizontal(classes="bead-modal-buttons"):
                yield Button("Add note  Ctrl+S", id="bead-note-save", variant="primary")
                yield Button("Cancel  Esc", id="bead-note-cancel")

    def _hint_text(self) -> str:
        return (
            "@<path> attaches a file snapshot · Tab completes paths · "
            "paste a file path to attach it · @@ for a literal @"
        )

    def _audience_text(self) -> str:
        if not self.show_audience_toggle:
            return ""
        text = "Attachments: automatic (SASE decides)"
        if self.audience_requested == "private":
            text = "Attachments: 🔒 private (narrows freely)"
        elif self.audience_requested == "public":
            text = "Attachments: 🌐 public (confirms on save)"
        return _with_key(text, self._audience_key)

    def _refresh_audience_label(self) -> None:
        try:
            label = self.query_one("#bead-note-audience", Label)
        except Exception:
            return
        label.update(self._audience_text())
        label.display = self.show_audience_toggle

    def toggle_audience(self) -> str:
        """Cycle auto → private → public; a no-op with the toggle hidden."""
        if not self.show_audience_toggle:
            return self.audience_requested
        order = list(AUDIENCE_MODES)
        try:
            next_mode = order[(order.index(self.audience_requested) + 1) % len(order)]
        except ValueError:
            next_mode = "auto"
        self.audience_requested = next_mode
        self._refresh_audience_label()
        return next_mode

    def action_toggle_audience(self) -> None:
        self.toggle_audience()

    def on_mount(self) -> None:
        error_label = self.query_one("#bead-note-error", Label)
        error_label.display = bool(self.initial_error)
        self._refresh_audience_label()
        self.query_one("#bead-note-interrupt", Checkbox).display = False
        text_area = self.query_one("#bead-note-text", _BeadNoteTextArea)
        text_area.move_cursor(text_area.document.end)
        text_area.focus()
        if self.find_bead is not None or self.find_interrupt is not None:
            self.run_worker(self._look_up(), exit_on_error=False)

    async def _look_up(self) -> None:
        """Find the bead, then a monitor to stop, and save if that was waited for."""
        if self.find_bead is not None:
            try:
                cwd = await asyncio.to_thread(self.find_bead)
            except Exception as exc:  # noqa: BLE001 - it explains why not to save.
                self._missing_bead = str(exc)
                self._stay_open(self._missing_bead)
                return
            self.query_one("#bead-note-text", _BeadNoteTextArea).attachment_cwd = cwd
            self._finding_bead = False
            if self._save_if_ready():
                return
        if self.find_interrupt is not None:
            await self._offer_interrupt(self.find_interrupt)
            self._save_if_ready()

    async def _offer_interrupt(
        self, find_interrupt: Callable[[], InterruptChoice | None]
    ) -> None:
        """Show the interrupt choice once a monitor to stop has been found."""
        try:
            choice = await asyncio.to_thread(find_interrupt)
        except Exception:  # noqa: BLE001 - a note never needs the offer.
            _logger.exception("Could not look for a monitor on %s", self.bead_id)
            choice = None
        chosen, self._unchecked_interrupt = self._unchecked_interrupt, None
        found = choice is not None and choice.monitor_id == chosen
        if choice is not None:
            self._interrupt_choice = choice
            checkbox = self.query_one("#bead-note-interrupt", Checkbox)
            # Content, not markup: the command may hold brackets.
            checkbox.label = Content(_with_key(choice.text, self._interrupt_key))
            checkbox.value = found
            checkbox.display = True
        if chosen is not None and not found:
            self._stay_open(
                "SASE could not find the monitor you chose to stop, "
                "so nothing will be stopped."
                if choice is None
                else "Its agent is waiting on a different monitor now, "
                "so nothing will be stopped unless you choose it again."
            )

    @property
    def interrupt_requested(self) -> str | None:
        """The ID of the monitor that saving would stop, if one is chosen."""
        if self._interrupt_choice is None:
            return None
        checkbox = self.query_one("#bead-note-interrupt", Checkbox)
        return self._interrupt_choice.monitor_id if checkbox.value else None

    def _stay_open(self, reason: str) -> None:
        """Drop a save that was waiting and say why, below any earlier error."""
        self._save_when_ready = False
        self._on_completion_hint("")
        self.show_error("\n".join(filter(None, (self.initial_error, reason))))

    def action_toggle_interrupt(self) -> None:
        """Tick or clear the interrupt choice, when there is one."""
        checkbox = self.query_one("#bead-note-interrupt", Checkbox)
        if checkbox.display:
            checkbox.toggle()

    def _on_completion_hint(self, message: str) -> None:
        try:
            hint = self.query_one("#bead-note-hint", Label)
        except Exception:
            return
        if message:
            hint.update(message)
        else:
            hint.update(self._hint_text())

    def show_error(self, message: str) -> None:
        """Show an inline authoring diagnostic; the typed text is kept."""
        self.initial_error = message
        try:
            error_label = self.query_one("#bead-note-error", Label)
        except Exception:
            return
        error_label.update(message)
        error_label.display = True

    @on(Button.Pressed)
    def _on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "bead-note-save":
            self.action_save()
        else:
            self.action_cancel()

    def action_save(self) -> None:
        note = self.query_one("#bead-note-text", _BeadNoteTextArea).text.strip()
        if not note:
            self.notify("Note cannot be empty", severity="error")
            return
        if self._missing_bead is not None:
            self.notify(self._missing_bead, severity="error", markup=False)
            return
        if self._finding_bead or self._unchecked_interrupt is not None:
            self._save_when_ready = True
            self._on_completion_hint(
                "Finding the bead, then saving…"
                if self._finding_bead
                else "Checking the monitor you chose to stop, then saving…"
            )
            return
        self._close(
            BeadNoteResult(
                note, self.audience_requested, interrupt=self.interrupt_requested
            )
        )

    def _save_if_ready(self) -> bool:
        """Finish a save that had to wait for a lookup; return whether it is done."""
        if not self._save_when_ready or not self.is_active:
            return False
        self._save_when_ready = False
        self.action_save()
        return not self.is_active

    @on(events.ScreenResume)
    def _on_uncovered(self) -> None:
        self._save_if_ready()

    def action_cancel(self) -> None:
        text = self.query_one("#bead-note-text", _BeadNoteTextArea).text
        self._close(BeadNoteDraft(text, self.audience_requested))

    def _close(self, result: BeadNoteResult | BeadNoteDraft) -> None:
        # Dismissing a dialog that is not on top would close the one that is.
        if self.is_active:
            self.dismiss(result)


__all__ = [
    "AUDIENCE_MODES",
    "BeadNoteDraft",
    "BeadNoteModal",
    "BeadNoteResult",
    "_BeadNoteTextArea",
    "_attachment_trigger_at",
    "_complete_attachment_prefix",
    "_format_pasted_path_for_note",
    "_longest_common_prefix",
]
