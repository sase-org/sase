"""What the Add note dialog does once a person submits it, without the app."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

from sase.ace.tui.actions.artifacts_beads import ArtifactsBeadsActionsMixin
from sase.ace.tui.widgets.artifacts.beads_list import BeadRow
from sase.bead.model import Issue, IssueType


class NoteHost(ArtifactsBeadsActionsMixin):
    """The mixin with workers that run at once."""

    def __init__(self) -> None:
        self.notify = Mock()
        self.workers: list[str] = []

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


def add_interrupting_note(workspace: Path, bead_id: str, text: str) -> NoteHost:
    """Submit *text* with the choice to stop the monitor."""
    # The pane's own copy of the bead is older than the note and its assignee.
    stale = Issue(id=bead_id, title="Worked bead", issue_type=IssueType.PLAN)
    host = NoteHost()
    host._submit_bead_mutation(
        SimpleNamespace(  # type: ignore[arg-type]
            snapshot=SimpleNamespace(workspace_dirs={"alpha": str(workspace)}),
            request_explicit_refresh=Mock(),
        ),
        BeadRow("epic", f"epic:{bead_id}", "alpha", stale),
        operation="note",
        display_name="Add note",
        success_message="Added.",
        mutation=lambda project: project.append_note(bead_id, text, author="me"),
        commit_operation="note",
        interrupt=True,
    )
    return host


__all__ = ["NoteHost", "add_interrupting_note"]
