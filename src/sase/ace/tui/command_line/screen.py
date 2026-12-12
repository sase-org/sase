"""Centered Command Line panel screen (bound to ``:``).

View-only composition over the app-held
:class:`~sase.ace.tui.command_line.session.CommandLineSession`: transcript,
input row with the implicit ``❯ sase `` prefix, a signature/hint row, and the
completion popup in a tray beneath the input. The title, working-context
chip, key hints and running count live on the frame's borders (see
:class:`~sase.ace.tui.command_line.chrome.CommandLineFrame`). Submission
creates an optimistic block plus an observer placeholder at once, then
submits in a thread worker; failures turn the block red and restore the
line. Tailing and exit settling reuse the proc plumbing from the proc-plumbing
phase (``ProcLogCursor``, exit watches, ref-counted tails).

The completion-popup phase wires the frozen ``CommandLineGrammar`` into the
input: every edit resolves synchronously (tokens, slot, diagnostics,
signature, run policy), the floating popup shows Rust-ranked candidates
fed by in-memory TUI entities plus debounced providers, and the signature
row renders the live signature with its policy chips.
NORMAL-mode block navigation (``j``/``k``/``g``/``G`` plus the block action
keys) is handled here; the input widget forwards those keys while in NORMAL
mode so they never edit the line.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any, cast

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import BindingsMap
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Static

from sase.ace.tui.command_line.block_render import (
    BLOCK_SPINNER_FRAMES,  # noqa: F401 - re-exported for golden tests.
)
from sase.ace.tui.command_line.chrome import CommandLineFrame
from sase.ace.tui.command_line.builtins import (
    BuiltinOutcome,
    builtin_name_for,
    render_help,
    render_history,
    run_cd,
    run_clear,
)
from sase.ace.tui.command_line.extras import (
    doc_peek_for_highlight,
    doc_peek_visible,
    empty_state_hint,
    empty_state_rows,
    marked_insert_text,
    marked_values_for_kind,
    provider_unavailable_note,
    rank_history_entries,
    selected_entity_kind,
    slot_is_variadic,
)
from sase.ace.tui.command_line.context import (
    CommandLineContext,
    resolve_launch_cwd,
    resolve_working_context,
    working_context_chip,
)
from sase.ace.tui.command_line.policies import (
    append_confirm_flag,
    deny_note_for,
    run_in_terminal,
    submit_route_for,
)
from sase.ace.tui.command_line.grammar import (
    command_line_grammar_for,
    ensure_command_line_grammar_loaded,
    is_command_line_grammar_pending,
    resolve_command_line,
)
from sase.ace.tui.command_line.history import CommandLineHistory
from sase.ace.tui.command_line.input import (
    COMMAND_LINE_PREFIX,
    CommandLineInput,
    command_line_keymaps_for,
)
from sase.ace.tui.keymaps import build_command_line_bindings
from sase.ace.tui.keymaps.app_keymaps import CommandLineKeymaps
from sase.ace.tui.keymaps.defaults import load_builtin_command_line_defaults
from sase.ace.tui.command_line.popup import (
    CommandLinePopup,
    CompletionPopupState,
    PopupDecision,
    popup_footer,
)
from sase.ace.tui.command_line.restore import (
    block_from_proc,
    load_block_tail_text,
    read_command_line_store_rows,
    refresh_pruned_flags,
    restore_missing_blocks,
)
from sase.ace.tui.command_line.session import (
    CommandLineBlock,
    CommandLineSession,
    command_line_session_for,
    tokenize_command_line,
)
from sase.ace.tui.command_line.signature import signature_hint_line
from sase.ace.tui.command_line.sources import (
    PROVIDER_DEBOUNCE_SECONDS,
    ProviderCache,
    collect_dynamic_candidates,
    needs_provider_fetch,
    selected_entity_values,
)
from sase.ace.tui.command_line.submit import (
    PreparedSubmit,
    apply_local_block,
    apply_submit_failure,
    apply_submit_success,
    capture_resolve_context,
    prepare_submit,
    submit_in_worker,
)
from sase.ace.tui.command_line.transcript import CommandLineTranscript
from sase.ace.tui.widgets.single_line_vim_text_area import SingleLineVimTextArea
from sase.completion.command_line_grammar import LineContext

#: Idle hint shown in the signature row before the resolver lands.
from sase.ace.tui.command_line.screen_completion import CommandLineScreenCompletionMixin
from sase.ace.tui.command_line.screen_constants import (
    COMMAND_LINE_BLOCK_HINTS,
    COMMAND_LINE_IDLE_HINT,
    COMMAND_LINE_INDEXING_HINT,
    COMMAND_LINE_INPUT_HINTS,
    COMMAND_LINE_MENU_HINTS,
    COMMAND_LINE_SEARCH_HINT,
)
from sase.ace.tui.command_line.screen_navigation import CommandLineScreenNavigationMixin
from sase.ace.tui.command_line.screen_popup_layout import (
    CommandLineScreenPopupLayoutMixin,
)
from sase.ace.tui.command_line.screen_submission import CommandLineScreenSubmissionMixin


class CommandLineScreen(
    CommandLineScreenSubmissionMixin,
    CommandLineScreenNavigationMixin,
    CommandLineScreenCompletionMixin,
    CommandLineScreenPopupLayoutMixin,
    ModalScreen[None],
):
    """Centered ``:`` Command Line panel."""

    FOOTPRINT_SCOPE = "command_line"

    #: Instance bindings replace this: they are built from the live
    #: ``ace.keymaps.command_line`` scope (see :meth:`__init__` and
    #: :meth:`on_mount`), so user overrides take effect on open.
    BINDINGS = []

    DEFAULT_CSS = """
    CommandLineScreen {
        align: center middle;
    }
    #command-line-frame {
        width: 96%;
        max-width: 200;
        height: 80%;
        border: round $primary;
        border-title-color: $text;
        border-subtitle-color: $text;
        background: $surface;
    }
    #command-line-frame.full-height {
        height: 100%;
    }
    #command-line-transcript {
    }
    #command-line-input-row {
        height: 3;
    }
    #command-line-prefix {
        width: auto;
        padding-top: 1;
    }
    #command-line-input {
        width: 1fr;
        height: 3;
    }
    #command-line-hint-row {
        height: 1;
    }
    /* The popup sits in the tray beneath the input; its size and offset
       are set from the geometry helpers at layout. */
    #command-line-completion-tray {
        width: 100%;
        height: 13;
    }
    #command-line-popup-float {
        width: auto;
        height: auto;
    }
    #command-line-popup-card {
        width: auto;
        height: auto;
        border: round $primary;
        background: $surface;
    }
    #command-line-popup {
        width: 100%;
        height: 1fr;
        border: none;
        padding: 0;
        background: $surface;
        text-wrap: nowrap;
        text-overflow: ellipsis;
    }
    #command-line-popup-footer {
        height: 1;
        padding: 0 1;
    }
    #command-line-doc-peek {
        width: auto;
        max-width: 60;
        height: auto;
        max-height: 12;
        border: round $primary;
        background: $surface;
        padding: 0 1;
        margin: 0 0 0 1;
    }
    """

    def __init__(
        self, *args: Any, keymaps: CommandLineKeymaps | None = None, **kwargs: Any
    ) -> None:
        super().__init__(*args, **kwargs)
        seed = keymaps or CommandLineKeymaps(**load_builtin_command_line_defaults())
        self._bindings = BindingsMap(build_command_line_bindings(seed))
        self._working_context: CommandLineContext | None = None
        self._walk_anchor: str | None = None
        self._history_walk_line: str | None = None
        self._applying_history = False
        self._tail_tokens: dict[str, str] = {}
        self._resolve_context: LineContext | None = None
        self._resolved_line: str | None = None
        self._popup_state = CompletionPopupState()
        self._provider_cache = ProviderCache()
        self._provider_task: asyncio.Task[None] | None = None
        self._popup_completion: dict[str, Any] = {}
        self._help_cache: dict[tuple[tuple[str, ...], str], dict[str, Any]] = {}
        self._history_search_active = False
        self._empty_state_active = False
        self._last_completion_kind = ""
        self._doc_peek_text = ""
        self._last_tray_rows = -1

    @property
    def session(self) -> CommandLineSession:
        """Return the app-held session backing this screen."""
        return command_line_session_for(self.app)

    @property
    def _history(self) -> CommandLineHistory:
        """Return the session-held history, creating the holder on first use."""
        session = self.session
        if session.command_history is None:
            session.command_history = CommandLineHistory()
        return session.command_history

    def compose(self) -> ComposeResult:
        """Compose the frame: transcript, input, hint, and the tray popup.

        The title, chip, key hints and running count live on the frame's
        borders (see :class:`CommandLineFrame`).
        """
        with CommandLineFrame(id="command-line-frame"):
            yield CommandLineTranscript(id="command-line-transcript")
            with Horizontal(id="command-line-input-row"):
                yield Static(
                    Text(COMMAND_LINE_PREFIX, style="dim"), id="command-line-prefix"
                )
                yield CommandLineInput()
            yield Static(COMMAND_LINE_IDLE_HINT, id="command-line-hint-row")
            with Vertical(id="command-line-completion-tray"):
                float_ = Horizontal(id="command-line-popup-float")
                float_.display = False
                with float_:
                    with Vertical(id="command-line-popup-card"):
                        popup = CommandLinePopup()
                        popup.display = False
                        yield popup
                        footer = Static("", id="command-line-popup-footer")
                        footer.display = False
                        yield footer
                    peek = Static("", id="command-line-doc-peek")
                    peek.display = False
                    yield peek

    def on_command_line_frame_resized(self) -> None:
        """Re-size the completion tray when the frame's size changes."""
        self._layout_popup()

    async def on_mount(self) -> None:
        """Restore session state, resolve context, and start tailing."""
        self._bindings = BindingsMap(
            build_command_line_bindings(command_line_keymaps_for(self))
        )
        try:
            self.refresh_bindings()
        except Exception:  # noqa: BLE001 - binding refresh is best effort.
            pass
        session = self.session
        frame = self.query_one("#command-line-frame", CommandLineFrame)
        if session.full_height:
            frame.add_class("full-height")
        restored_input = self.query_one(CommandLineInput)
        restored_input.set_line(session.draft)
        try:
            restored_input.move_cursor((0, session.draft_cursor))
        except Exception:  # noqa: BLE001 - cursor restore is best effort.
            pass
        pending_focus = session.focus_block_proc_id
        session.focus_block_proc_id = None
        if not session.restored:
            session.restored = True
            run_worker = getattr(self.app, "run_worker", None)
            if callable(run_worker):
                run_worker(self._restore_worker(pending_focus), exclusive=False)
            elif pending_focus is not None:
                self._focus_proc_block(pending_focus)
        elif pending_focus is not None:
            if not self._focus_proc_block(pending_focus):
                run_worker = getattr(self.app, "run_worker", None)
                if callable(run_worker):
                    run_worker(
                        self._ensure_focus_worker(pending_focus), exclusive=False
                    )
        self._refresh_transcript()
        try:
            self.transcript.anchor()
        except Exception:  # noqa: BLE001 - anchor is best effort.
            pass
        self._update_running()
        self._update_hints()
        restored_input.focus()
        self._ensure_history_loaded()
        context = await asyncio.to_thread(resolve_working_context, self.app, session)
        self._working_context = context
        self._update_chip()
        self._update_ghost()
        self.transcript.start_tail_task()
        ensure_command_line_grammar_loaded(
            self.app, on_ready=self._on_grammar_ready_from_worker
        )
        self._refresh_completion()
        self._maybe_show_palette_moved_tip()

    def _ensure_history_loaded(self) -> None:
        """Load session-held history once, off-thread; reopens reuse it."""
        session = self.session
        if session.history_loaded or session.history_loading:
            return
        session.history_loading = True
        # Create the holder now so submits landing before the load lands
        # still update memory instead of dropping entries.
        _ = self._history
        run_worker = getattr(self.app, "run_worker", None)
        if not callable(run_worker):
            session.history_loading = False
            return
        try:
            run_worker(self._load_history_worker(), exclusive=False)
        except Exception:  # noqa: BLE001 - history is best effort.
            session.history_loading = False

    async def _load_history_worker(self) -> None:
        """Read the history store off-thread into the session holder."""
        from sase.history.command_line import load_command_line_history

        try:
            entries = await asyncio.to_thread(load_command_line_history)
        except Exception:  # noqa: BLE001 - history is best effort.
            entries = []
        session = self.session
        history = self._history
        # Keep submissions remembered while the load was in flight: they are
        # already newest-first at the front, so append only stored lines the
        # holder does not already have.
        try:
            known = {entry.line for entry in history.entries}
            history.entries.extend(
                entry for entry in entries if entry.line not in known
            )
            history.cursor = None
        except Exception:  # noqa: BLE001 - history is best effort.
            pass
        session.history_loaded = True
        session.history_loading = False
        try:
            self._update_ghost()
        except Exception:  # noqa: BLE001 - ghost refresh is best effort.
            pass
        try:
            self._refresh_completion()
        except Exception:  # noqa: BLE001 - refresh is best effort.
            pass

    def _maybe_show_palette_moved_tip(self) -> None:
        """Show the one-time ``:``/``;`` flip tip in the hint row."""
        from sase.ace.tui.command_line.palette_moved_tip import (
            COMMAND_LINE_PALETTE_MOVED_TIP,
            mark_palette_moved_tip_shown,
        )

        session = self.session
        if session.palette_tip_show is False:
            return
        if session.palette_tip_show is True:
            try:
                self.query_one("#command-line-hint-row", Static).update(
                    COMMAND_LINE_PALETTE_MOVED_TIP
                )
            except Exception:  # noqa: BLE001 - unmounted screen cannot render.
                return
            # Cache first so a reopen does no disk I/O; the write lands
            # off-thread below.
            session.palette_tip_show = False
            run_worker = getattr(self.app, "run_worker", None)
            if callable(run_worker):
                try:
                    run_worker(self._persist_palette_tip_worker(), exclusive=False)
                except Exception:  # noqa: BLE001 - marker writes are best effort.
                    pass
            else:
                try:
                    mark_palette_moved_tip_shown()
                except Exception:  # noqa: BLE001 - marker writes are best effort.
                    pass
            return
        run_worker = getattr(self.app, "run_worker", None)
        if not callable(run_worker):
            return
        try:
            run_worker(self._load_palette_tip_worker(), exclusive=False)
        except Exception:  # noqa: BLE001 - tip reads are best effort.
            pass

    async def _load_palette_tip_worker(self) -> None:
        """Read the tip marker off-thread, cache it, and show the tip once."""
        from sase.ace.tui.command_line.palette_moved_tip import (
            has_shown_palette_moved_tip,
        )

        try:
            shown = await asyncio.to_thread(has_shown_palette_moved_tip)
        except Exception:  # noqa: BLE001 - tip reads always degrade.
            return
        session = self.session
        # Cache first: a reopen before this worker lands reuses the decision
        # instead of re-reading the marker.
        session.palette_tip_show = not shown
        if shown:
            return
        self._maybe_show_palette_moved_tip()

    async def _persist_palette_tip_worker(self) -> None:
        """Persist the tip marker off-thread; the loop never touches disk."""
        from sase.ace.tui.command_line.palette_moved_tip import (
            mark_palette_moved_tip_shown,
        )

        try:
            await asyncio.to_thread(mark_palette_moved_tip_shown)
        except Exception:  # noqa: BLE001 - marker writes are best effort.
            pass

    def _on_grammar_ready_from_worker(self) -> None:
        """Refresh after the loop-owned grammar loader has completed."""
        if not self.is_attached or self.app.screen is not self:
            return
        self._refresh_completion_after_grammar()

    def _refresh_completion_after_grammar(self) -> None:
        """Refresh the popup once the grammar handle lands (UI thread)."""
        try:
            self._refresh_completion()
        except Exception:  # noqa: BLE001 - refresh is best effort.
            pass

    async def _restore_worker(self, pending_focus: str | None) -> None:
        """Rebuild the transcript from the proc store once per app session."""
        app = self.app
        session = self.session
        try:
            rows = await asyncio.to_thread(read_command_line_store_rows)
        except Exception:  # noqa: BLE001 - restore is best effort.
            rows = []
        try:
            restore_missing_blocks(session, rows)
            refresh_pruned_flags(session, {row.proc_id for row in rows})
            observer = getattr(app, "_proc_observer", None)
            for block in session.blocks:
                if block.running and block.proc_id is not None and observer is not None:
                    try:
                        observer.register_exit_watch(block.proc_id)
                    except Exception:  # noqa: BLE001 - watches are best effort.
                        pass
            if pending_focus is not None:
                self._focus_proc_block(pending_focus)
                if session.block_for_proc(pending_focus) is None:
                    for row in rows:
                        if row.proc_id == pending_focus:
                            rebuilt = block_from_proc(row)
                            if rebuilt is not None:
                                session.blocks.append(rebuilt)
                                self._focus_proc_block(pending_focus)
                            break
        except Exception:  # noqa: BLE001 - restore never breaks the panel.
            pass
        self._refresh_transcript()
        self._update_running()
        self._update_hints()

    async def _ensure_focus_worker(self, proc_id: str) -> None:
        """Add a store-backed block for a Procs jump, then select it."""
        from sase.ace.tui.command_line.restore import (
            append_proc_block,
            read_proc_for_block,
        )

        session = self.session
        try:
            # The store read runs off-thread; the block build and append
            # stay on the UI thread, which owns session.blocks.
            if session.block_for_proc(proc_id) is None:
                proc = await asyncio.to_thread(read_proc_for_block, proc_id)
                if proc is not None:
                    append_proc_block(session, proc)
        except Exception:  # noqa: BLE001 - focus is best effort.
            pass
        if session.block_for_proc(proc_id) is None:
            try:
                self.notify("Proc record pruned", severity="warning")
            except Exception:  # noqa: BLE001 - notify is best effort.
                pass
            return
        self._focus_proc_block(proc_id)
        self._refresh_transcript()
        self._update_hints()

    def _focus_proc_block(self, proc_id: str) -> bool:
        """Select the block tracking *proc_id*; False when it is missing."""
        session = self.session
        block = session.block_for_proc(proc_id)
        if block is None:
            return False
        session.select_block(block.block_id)
        self._ensure_block_tail(block)
        return True

    def _ensure_block_tail(self, block: CommandLineBlock) -> None:
        """Lazily load a viewed block's tail in a worker (repaints after)."""
        if block.tail_loaded or block.proc_id is None:
            return
        run_worker = getattr(self.app, "run_worker", None)
        if not callable(run_worker):
            return
        run_worker(self._load_tail_worker(block.block_id), exclusive=False)

    async def _load_tail_worker(self, block_id: str) -> None:
        """Read one block's lazy tail off-thread, then repaint."""
        block = self.session.block_by_id(block_id)
        if block is None:
            return
        try:
            await asyncio.to_thread(load_block_tail_text, block)
        except Exception:  # noqa: BLE001 - lazy tails are best effort.
            return
        self._refresh_transcript()

    async def on_unmount(self) -> None:
        """Persist the draft and stop tail polling."""
        self._store_draft()
        task, self._provider_task = self._provider_task, None
        if task is not None:
            task.cancel()
        try:
            self.transcript.stop_tail_task()
        except Exception:  # noqa: BLE001 - teardown is best effort.
            pass
        observer = getattr(self.app, "_proc_observer", None)
        unsubscribe = getattr(observer, "unsubscribe_tail", None)
        for token in self._tail_tokens.values():
            try:
                if callable(unsubscribe):
                    unsubscribe(token)
            except Exception:  # noqa: BLE001 - teardown is best effort.
                pass
        self._tail_tokens.clear()


__all__ = [
    "COMMAND_LINE_BLOCK_HINTS",
    "COMMAND_LINE_IDLE_HINT",
    "COMMAND_LINE_INDEXING_HINT",
    "COMMAND_LINE_INPUT_HINTS",
    "COMMAND_LINE_MENU_HINTS",
    "COMMAND_LINE_PREFIX",
    "COMMAND_LINE_SEARCH_HINT",
    "CommandLineScreen",
]
