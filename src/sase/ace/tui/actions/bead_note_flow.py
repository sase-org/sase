"""Add a note to a bead from any tab, without losing what was typed.

The text is always in one of three places: the open dialog, a save that is
running, or the bead's drafts. A save that fails gives its text back.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.terminal_text import strip_terminal_controls

from ..modals.bead_note_modal import (
    BeadNoteDraft,
    BeadNoteModal,
    BeadNoteResult,
    NoteTarget,
)
from ._bead_note_drafts import BeadNoteDrafts, ProjectBead, joined_draft
from ._bead_note_store import (
    NoteSave,
    NoteSaveQueue,
    SavedNote,
    find_bead_for_note,
    find_note_outlook,
)
from .proc_actions import TrackedProcResult

if TYPE_CHECKING:
    from sase.bead.changes.interrupt import InterruptChoice
    from sase.bead.changes.outlook import NoteOutlook
    from sase.bead.model import Issue


def open_bead_note(
    app: Any, project: str, bead_id: str, *, after_save: Callable[[], None]
) -> None:
    """Open the Add note dialog for one bead of the project with key *project*.

    *after_save* refreshes the caller. It runs on the UI thread, once the note
    is saved and again once a monitor was asked to stop.
    """
    _BeadNoteFlow(app, project, bead_id, after_save).open()


@dataclass
class _NoteState:
    """What outlives one dialog, for the whole app."""

    drafts: BeadNoteDrafts = field(default_factory=BeadNoteDrafts)
    saves: dict[ProjectBead, NoteSaveQueue] = field(default_factory=dict)


def _note_state(app: Any) -> _NoteState:
    state = getattr(app, "_bead_note_state", None)
    if not isinstance(state, _NoteState):
        state = app._bead_note_state = _NoteState()
    return state


class _BeadLookup:
    """What one dialog finds out about its bead, off the UI thread."""

    def __init__(self, bead: ProjectBead) -> None:
        self._bead = bead
        self._issue: Issue | None = None
        self.checkout: Path | None = None

    def find_bead(self) -> NoteTarget:
        self.checkout, self._issue = find_bead_for_note(*self._bead)
        title = " ".join(strip_terminal_controls(str(self._issue.title)).split())
        return NoteTarget(title, self.checkout)

    def find_outlook(self) -> NoteOutlook | None:
        if self.checkout is None or self._issue is None:
            return None
        return find_note_outlook(self.checkout, self._issue)

    def find_interrupt(self) -> InterruptChoice | None:
        from sase.bead.changes.interrupt import interrupt_choice

        return None if self._issue is None else interrupt_choice(self._issue)


class _BeadNoteFlow:
    """One bead's notes, from the dialog to the stored note and the stop."""

    def __init__(
        self, app: Any, project: str, bead_id: str, after_save: Callable[[], None]
    ) -> None:
        self._app = app
        self._project = project
        self._bead_id = bead_id
        self._bead: ProjectBead = (project, bead_id)
        self._after_save = after_save
        self._state = _note_state(app)

    def open(self, *, error: str | None = None, interrupt: str | None = None) -> None:
        """Show the dialog with the bead's drafts.

        *interrupt* is the monitor chosen before the dialog had to reopen. A
        draft never brings that choice back.
        """
        drafts = self._state.drafts.of(self._bead)
        shown = joined_draft(drafts)
        lookup = _BeadLookup(self._bead)

        def closed(result: BeadNoteResult | BeadNoteDraft | None) -> None:
            if result is None:
                # Something else closed the dialog; its drafts are still here.
                return
            self._state.drafts.drop(self._bead, drafts)
            if isinstance(result, BeadNoteDraft):
                self._state.drafts.keep(self._bead, result)
                return
            # The dialog does not save before it has found the bead.
            assert lookup.checkout is not None
            self._submit(result, lookup.checkout)

        self._app.push_screen(
            BeadNoteModal(
                self._bead_id,
                initial_value=shown.text,
                error=error,
                audience_requested=shown.audience_requested,
                find_bead=lookup.find_bead,
                find_outlook=lookup.find_outlook,
                find_interrupt=lookup.find_interrupt,
                interrupt_requested=interrupt,
                keymaps=getattr(self._app, "_keymap_registry", None),
            ),
            closed,
        )

    def _submit(self, result: BeadNoteResult, checkout: Path) -> None:
        if result.audience_requested != "public":
            self.save(result, checkout)
            return
        # Widening needs an explicit confirmation. Outcomes that policy blocks
        # still fail in the worker and reopen the dialog with the reason.
        from ..modals.confirm_action_modal import ConfirmActionModal

        draft = _as_draft(result)
        self._state.drafts.keep(self._bead, draft)

        def confirmed(value: bool | None) -> None:
            if not value:
                self.open(interrupt=result.interrupt)
                return
            self._state.drafts.drop(self._bead, [draft])
            self.save(result, checkout, audience_confirmed=True)

        self._app.push_screen(
            ConfirmActionModal(
                "Publish attachments",
                "Publish new attachments publicly where policy allows? "
                "Policy-blocked files stay private, and publication "
                "is irreversible.",
                subject=self._bead_id,
                confirm_label="Publish",
            ),
            confirmed,
        )

    def save(
        self,
        result: BeadNoteResult,
        checkout: Path,
        *,
        audience_confirmed: bool = False,
    ) -> None:
        """Save the note in a worker of its own.

        The toast waits for the write. It mirrors the CLI reply: each
        attachment's audience, then when the bead's agent sees the note.
        """
        save = NoteSave(
            self._project,
            self._bead_id,
            checkout,
            result.text,
            result.audience_requested,
            audience_confirmed,
            stops_monitor=result.interrupt is not None,
        )
        queue = self._state.saves.setdefault(self._bead, NoteSaveQueue())
        queue.add(save)

        def completed(completion: Any) -> None:
            if not completion.success:
                self._give_back(result, completion.message)
                return
            saved: SavedNote = completion.payload
            self._toast(
                completion.message, "information" if saved.published else "warning"
            )
            _forget_cached_bead(self._app, self._project, self._bead_id)
            self._after_save()
            if result.interrupt is not None and saved.published:
                self._stop_monitor(result.interrupt, saved, checkout)

        self._app._submit_session_worker(
            "bead-note",
            lambda: queue.finish(save),
            display_name=f"Add note · {self._bead_id}",
            cl_name=self._bead_id,
            project_file=str(checkout),
            on_complete=completed,
        )

    def _give_back(self, result: BeadNoteResult, problem: str) -> None:
        """Return the text of a note that was not saved to the person."""
        self._state.drafts.keep(self._bead, _as_draft(result))
        message = f"Could not add your note to {self._bead_id}: {problem}"
        if _is_typing_elsewhere(self._app):
            self._toast(
                f"{message}\nYour text is kept. "
                f"Open Add note on {self._bead_id} to get it back.",
                "error",
            )
            return
        self._toast(message, "error")
        self.open(error=problem, interrupt=result.interrupt)

    def _stop_monitor(self, monitor_id: str, saved: SavedNote, checkout: Path) -> None:
        """Do what ``sase bead note -i`` does once the note is saved.

        A worker of its own: the stop can take half a minute, and the note is
        already safe.
        """
        name = f"Stop monitor · {self._bead_id}"

        def stop() -> TrackedProcResult[None]:
            from sase.bead.changes.interrupt import interrupt_for_note

            reply = interrupt_for_note(
                saved.watch,
                saved.issue,
                saved.issue.notes[-1],
                expected_monitor_id=monitor_id,
            )
            lines = list(reply.lines)
            if reply.left_alone and saved.watch is not None:
                lines += saved.watch.replies([self._bead_id])
            return TrackedProcResult(reply.ok, "\n".join(lines))

        def completed(completion: Any) -> None:
            self._after_save()
            if completion.success:
                self._toast(completion.message, "information")
            else:
                self._toast(f"{name} failed: {completion.message}", "error")

        self._app._submit_session_worker(
            "bead-interrupt",
            stop,
            display_name=name,
            cl_name=self._bead_id,
            project_file=str(checkout),
            # Per monitor: its agent may wait on the next one before this ends.
            dedup_key=f"beads:interrupt:{self._project}:{self._bead_id}:{monitor_id}",
            on_complete=completed,
            duplicate_message=(
                f"Already stopping the monitor on {self._bead_id}. "
                "Its agent will see this note too."
            ),
        )

    def _toast(self, message: str, severity: str) -> None:
        self._app.notify(message, severity=severity, markup=False)


def _as_draft(result: BeadNoteResult) -> BeadNoteDraft:
    return BeadNoteDraft(result.text, result.audience_requested)


def _is_typing_elsewhere(app: Any) -> bool:
    """Return whether opening a dialog now would take the keyboard from someone."""
    from textual.widgets import Input, TextArea

    return (
        len(app.screen_stack) > 1
        or app._prompt_input_active()
        or isinstance(app.focused, Input | TextArea)
    )


def _forget_cached_bead(app: Any, project: str, bead_id: str) -> None:
    """Make the Agents tab read one bead again instead of showing its old notes."""
    from ..models._agent_associated_plan_cache import forget_bead_plan_enrichment
    from ..models.agent_session_preview_cache import forget_bead_session_previews
    from ..widgets.prompt_panel import AgentPromptPanel
    from ..widgets.prompt_panel._agent_display_header_summary_cache import (
        expire_bead_header_lane,
    )

    forget_bead_plan_enrichment(project, bead_id)
    forget_bead_session_previews(project, bead_id)
    for panel in app.query(AgentPromptPanel):
        expire_bead_header_lane(panel, project, bead_id)


__all__ = ["open_bead_note"]
