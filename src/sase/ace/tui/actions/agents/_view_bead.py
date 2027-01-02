"""Open the bead card of the selected Agents-tab row."""

from __future__ import annotations

from typing import Any

from ...models.row_bead import BeadToView, NoRowBead, bead_to_view
from ._archive_actions import archive_read_target, archive_ui_active
from ._bead_note import selected_detail_refresher, selected_inbox_row


def can_view_bead(app: Any) -> bool:
    """Return whether View bead has a bead to open for the selected row."""
    return app.current_tab == "agents" and isinstance(_selected_bead(app), BeadToView)


def view_selected_bead(app: Any) -> None:
    """Open the bead card for the highlighted row, or say why it has no bead."""
    found = _selected_bead(app)
    if isinstance(found, NoRowBead):
        app.notify(found.reason, severity="warning", markup=False)
        return
    from sase.project_display_names import project_display_name_for

    from ...modals.bead_preview_modal import BeadPreviewModal
    from ...models.bead_preview import BeadStoreToFind

    project = found.bead.project
    app.push_screen(
        BeadPreviewModal(
            BeadStoreToFind(project, project_display_name_for(project)),
            found.bead.bead_id,
            why=found.why,
            after_note=selected_detail_refresher(app),
        )
    )


def _selected_bead(app: Any) -> BeadToView | NoRowBead:
    if not archive_ui_active(app):
        return bead_to_view(selected_inbox_row(app), app._agents_with_children)
    # Never the Inbox row parked behind the Archive, nor its neighbors.
    run = archive_read_target(app)
    if run is None:
        return NoRowBead(_why_no_archived_run(app))
    return bead_to_view(run, [run])


def _why_no_archived_run(app: Any) -> str:
    from ...models.agent_archive_view import ARCHIVE_ROW_AGENT
    from ._archive_view import archive_read_only_context, get_agents_tab_selection

    selection = get_agents_tab_selection(app)
    if selection.row_kind != ARCHIVE_ROW_AGENT:
        return "Select an agent first."
    name = (selection.light_row or {}).get("agent_name") or "This row"
    context = archive_read_only_context(app)
    if context is not None and context.unreadable:
        return f"SASE cannot read the record of {name}, so its bead is unknown."
    return f"{name} is still loading. Try again in a moment."


__all__ = ["can_view_bead", "view_selected_bead"]
