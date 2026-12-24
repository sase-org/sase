"""What the Add note dialog does once a person submits it, without the app."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from unittest.mock import Mock

from sase.ace.tui.actions.bead_note_flow import _BeadNoteFlow
from sase.ace.tui.modals.bead_note_modal import BeadNoteResult
from sase.bead.changes.interrupt import interrupt_choice
from sase.bead.cli_common import get_read_view


class NoteHost:
    """The part of the app the flow uses, with workers that run at once."""

    def __init__(self, panels: Sequence[object] = ()) -> None:
        self.notify = Mock()
        self.after_save = Mock()
        self.workers: list[str] = []
        self.query = Mock(return_value=panels)

    def _submit_session_worker(
        self,
        proc_type: str,
        body: Callable[[], Any],
        *,
        on_complete: Callable[[Any], None],
        **_kwargs: Any,
    ) -> None:
        self.workers.append(proc_type)
        on_complete(body())

    def toasts(self) -> list[tuple[str, str]]:
        return [
            (call.args[0], call.kwargs["severity"])
            for call in self.notify.call_args_list
        ]


def add_note(
    checkout: Path,
    bead_id: str,
    text: str,
    *,
    interrupt: str | None = None,
    panels: Sequence[object] = (),
) -> NoteHost:
    """Submit *text*, with the choice to stop the monitor *interrupt* if given.

    *panels* are the mounted agent panels.
    """
    host = NoteHost(panels)
    flow = _BeadNoteFlow(host, "alpha", bead_id, host.after_save)
    flow.save(BeadNoteResult(text, interrupt=interrupt), checkout)
    return host


def add_interrupting_note(checkout: Path, bead_id: str, text: str) -> NoteHost:
    """Submit *text* and stop the monitor the dialog would offer to stop."""
    with get_read_view(cwd=checkout) as store:
        choice = interrupt_choice(store.show(bead_id))
    assert choice is not None, "the dialog would offer nothing to stop"
    return add_note(checkout, bead_id, text, interrupt=choice.monitor_id)


__all__ = ["NoteHost", "add_interrupting_note", "add_note"]
