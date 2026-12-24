"""Reading a bead for the Add note dialog, and writing the note.

Everything here blocks, so it runs in worker threads.
"""

from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

from sase.bead.model import Issue

from ._artifacts_beads_common import bead_note_author
from .proc_actions import TrackedProcResult

if TYPE_CHECKING:
    from sase.bead.changes.outlook import NoteOutlook, PersonChangeWatch

log = logging.getLogger(__name__)

#: Placements whose wires register a post-commit upload through the shared
#: outbox helper. ``public`` is included alongside the CLI's set so a
#: pure-public note still queues instead of stranding bytes locally.
_QUEUEABLE_PLACEMENTS = frozenset({"git", "large", "mixed", "public", "public_pending"})


class _BeadNoteUnavailableError(Exception):
    """There is no such bead to write to. The message is for the person."""


def find_bead_for_note(project: str, bead_id: str) -> tuple[Path, Issue]:
    """Return the project's primary checkout and the bead as it is there now.

    Never an agent's workspace: that can be reused while the person types.
    """
    from sase.bead.cli_common import get_read_view
    from sase.bead.workspace import resolve_primary_workspace_for_project
    from sase.project_display_names import project_display_name_for

    label = project_display_name_for(project)
    checkout = resolve_primary_workspace_for_project(project)
    if checkout is None:
        raise _BeadNoteUnavailableError(
            f"SASE cannot find the checkout of {label} on this machine, "
            "so this note cannot be saved."
        )
    try:
        with get_read_view(cwd=checkout) as store:
            return checkout, store.show(bead_id)
    except KeyError as exc:
        raise _BeadNoteUnavailableError(
            f"{bead_id} is not in the bead store of {label}, "
            "so this note cannot be saved."
        ) from exc
    except Exception as exc:
        log.exception("Could not read %s for a note", bead_id)
        raise _BeadNoteUnavailableError(
            f"SASE cannot read the bead store of {label}, so this note cannot be saved."
        ) from exc


def find_note_outlook(checkout: Path, issue: Issue) -> NoteOutlook | None:
    """Return who would see a note on *issue*, or ``None`` if SASE cannot tell."""
    from sase.bead.changes.outlook import note_outlook
    from sase.bead.cli_common import get_read_view

    with get_read_view(cwd=checkout) as store:
        beads_dir = store.beads_dir
    return note_outlook(beads_dir, issue)


@dataclass(frozen=True)
class SavedNote:
    """A note the store holds."""

    issue: Issue
    """The bead as the write left it, with the new note last."""

    watch: PersonChangeWatch | None
    published: bool = True
    """Whether the note got further than this machine, where that is needed."""


@dataclass(eq=False)
class NoteSave:
    """One note to save, and how that went once it was tried."""

    project: str
    bead_id: str
    checkout: Path
    text: str
    audience_requested: str
    audience_confirmed: bool
    stops_monitor: bool
    result: TrackedProcResult[SavedNote] | None = None

    def run(self) -> None:
        try:
            self.result = self._write()
        except KeyError:
            self.result = _failed(f"{self.bead_id} is no longer in the bead store.")
        except Exception as exc:  # noqa: BLE001 - the person gets their text back.
            log.warning("Could not add a note to %s", self.bead_id, exc_info=True)
            self.result = _failed(str(exc) or type(exc).__name__)

    def _write(self) -> TrackedProcResult[SavedNote]:
        from sase.bead.attachments.authoring import author_note_attachments
        from sase.bead.changes.outlook import watch_person_changes
        from sase.bead.cli_common import auto_commit_bead_store, bead_store_mutation
        from sase.bead.mutation_commit import require_mutation_commit_message

        noted: Issue | None = None
        watch: PersonChangeWatch | None = None
        lines = [f"Added note to {self.bead_id}"]
        try:
            with bead_store_mutation(
                auto_commit_bead_store, cwd=self.checkout
            ) as mutation:
                store = mutation.project
                watch = watch_person_changes(store.beads_dir, [self.bead_id])
                # Read here, so that ``@attachment:`` sees every earlier note.
                authored = author_note_attachments(
                    self.text,
                    notes=store.show(self.bead_id).notes,
                    cwd=self.checkout,
                    audience_requested=self.audience_requested,
                    audience_confirmed=self.audience_confirmed,
                )
                echo_rows = list(authored.echo_rows)
                wires = list(authored.attachments or [])
                upload = _plan_note_attachment_upload(
                    wires, echo_rows, project_key=self.project
                )
                noted = store.append_note(
                    self.bead_id,
                    authored.stored_text,
                    author=bead_note_author(store),
                    attachments=(wires or None),
                )
                _queue_note_attachment_upload(mutation, wires, echo_rows, upload)
                mutation.commit(require_mutation_commit_message("note", [noted.id]))
        except Exception as exc:  # noqa: BLE001 - raised again unless it is saved.
            if noted is None or not self._is_stored(noted):
                raise
            log.warning("Could not publish a note on %s", self.bead_id, exc_info=True)
            lines += [
                f"It is saved on this machine but not published yet: {exc}",
                *(["The monitor was not stopped."] if self.stops_monitor else []),
            ]
            return TrackedProcResult(
                True, "\n".join(lines), SavedNote(noted, watch, published=False)
            )
        lines += echo_rows
        if self.stops_monitor:
            lines.append("Stopping the monitor its agent is waiting on…")
        elif watch is not None:
            lines += watch.replies([self.bead_id])
        return TrackedProcResult(True, "\n".join(lines), SavedNote(noted, watch))

    def _is_stored(self, noted: Issue) -> bool:
        """Return whether the store has the note although saving it raised.

        Giving the text back would then invite the person to add it twice.
        """
        from sase.bead.cli_common import get_read_view

        try:
            with get_read_view(cwd=self.checkout) as store:
                stored = store.show(self.bead_id).notes
        except Exception:  # noqa: BLE001 - then nothing confirms the note.
            log.warning("Could not check a note on %s", self.bead_id, exc_info=True)
            return False
        return noted.notes[-1].id in {note.id for note in stored}


@dataclass(eq=False)
class NoteSaveQueue:
    """One bead's notes, saved one at a time in the order they were sent.

    Every note has its own worker. A worker saves whatever was sent before its
    own note first, so no worker ever waits for one that never started.
    """

    _waiting: deque[NoteSave] = field(default_factory=deque)
    _turn: Lock = field(default_factory=Lock)

    def add(self, save: NoteSave) -> None:
        self._waiting.append(save)

    def finish(self, save: NoteSave) -> TrackedProcResult[SavedNote]:
        """Return how *save*, which was added before, went. Blocks until it has."""
        with self._turn:
            while save.result is None:
                self._waiting.popleft().run()
            return save.result


def _failed(message: str) -> TrackedProcResult[SavedNote]:
    from sase.project_display_names import humanize_cl_names_in_text

    message = humanize_cl_names_in_text(message)
    return TrackedProcResult(False, message, error=message)


class _NoteUploadPlan:
    """Placement outcome for one TUI-authored note's attachment wires."""

    def __init__(
        self,
        placement: str = "skip",
        stores: Any = None,
        project_key: str | None = None,
        require_upload: bool = False,
    ) -> None:
        self.placement = placement
        self.stores = stores if stores is not None else {}
        self.project_key = project_key
        self.require_upload = require_upload


def _plan_note_attachment_upload(
    wires: list[dict[str, Any]],
    echo_rows: list[str],
    *,
    project_key: str,
) -> _NoteUploadPlan:
    """Run the pre-write half of the upload protocol for a TUI note.

    Returns a ``skip`` plan when there is nothing to queue. Uses the same
    :func:`pre_write_upload` helper as the CLI note verbs so TUI-authored
    attachments drain through the bead sync worker instead of staying
    local to this machine.
    """
    if not wires:
        return _NoteUploadPlan()
    from types import SimpleNamespace

    from sase.bead.attachments.upload import pre_write_upload

    bead_context = SimpleNamespace(project_key=project_key)
    placement, stores, resolved_key, require_upload = pre_write_upload(
        wires,
        echo_rows,
        local_only=False,
        bead_context=bead_context,
    )
    return _NoteUploadPlan(
        placement=placement,
        stores=stores,
        project_key=resolved_key,
        require_upload=require_upload,
    )


def _queue_note_attachment_upload(
    store_mutation: Any,
    wires: list[dict[str, Any]],
    echo_rows: list[str],
    plan: _NoteUploadPlan,
) -> None:
    """Register the post-write half of the upload protocol for a TUI note.

    A no-op unless :func:`_plan_note_attachment_upload` chose a queueable
    placement. The bead store's own ``run_pending_uploads`` hook drains or
    queues the registered rows after commit, exactly as for CLI writes.
    """
    if not wires or plan.placement not in _QUEUEABLE_PLACEMENTS:
        return
    from sase.bead.attachments.upload import post_write_queue

    post_write_queue(
        store_mutation,
        wires,
        echo_rows,
        placement=plan.placement,
        stores=plan.stores,
        project_key=plan.project_key,
        require_upload=plan.require_upload,
    )


__all__ = [
    "NoteSave",
    "NoteSaveQueue",
    "SavedNote",
    "find_bead_for_note",
    "find_note_outlook",
]
