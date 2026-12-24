"""Add a note to the bead of the selected Agents-tab row."""

from __future__ import annotations

from typing import Any

from ...models.row_bead import NoRowBead, RowBead, bead_for_row
from ._archive_actions import archive_ui_active, guard_archive_live_action


def can_add_bead_note(app: Any) -> bool:
    """Return whether Add note has a bead to open on the current tab."""
    if app.current_tab == "agents":
        return not archive_ui_active(app) and isinstance(_selected_bead(app), RowBead)
    if not beads_pane_active(app):
        return False
    pane = app._beads_pane()
    return pane is not None and pane.selected_row() is not None


def beads_pane_active(app: Any) -> bool:
    return (
        app.current_tab == "artifacts"
        and getattr(app, "current_artifacts_pane_key", None) == "beads"
    )


def add_note_to_selected_row(app: Any) -> None:
    """Open Add note for the highlighted row, or say why it has no bead."""
    if guard_archive_live_action(app, "add_bead_note"):
        return
    found = _selected_bead(app)
    if isinstance(found, NoRowBead):
        app.notify(found.reason, severity="warning", markup=False)
        return
    from ..bead_note_flow import open_bead_note

    selected = app._get_selected_agent().identity

    def refresh_detail() -> None:
        # The person may have moved on while the note was saving.
        if app.current_tab != "agents" or archive_ui_active(app):
            return
        row = app._get_selected_agent()
        if row is not None and row.identity == selected:
            app._refresh_agents_display(list_changed=False, defer_detail=True)

    open_bead_note(app, found.project, found.bead_id, after_save=refresh_detail)


def _selected_bead(app: Any) -> RowBead | NoRowBead:
    # A focused group heading leaves the row under it selected.
    grouped = getattr(app, "_current_group_key", None) is not None
    row = None if grouped else app._get_selected_agent()
    return bead_for_row(row, app._agents_with_children)


__all__ = ["add_note_to_selected_row", "beads_pane_active", "can_add_bead_note"]
