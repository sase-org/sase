"""Project-list state, rendering coordination, and selection actions."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from rich.text import Text
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from sase.ace.tui._app_watchers_footprint import note_scoped_key
from sase.ace.tui.keymaps import key_display_name
from sase.ace.tui.util.debounce import DetailPanelDebouncer
from sase.ace.tui.util.selection import (
    ProgrammaticSelectionGuard,
    restore_selection_by_identity,
)
from sase.core.project_lifecycle_wire import ProjectRecordWire, effective_project_name

from .config_center_session import ProjectsSessionState
from .pane_entry_jump import PaneEntryJumpMixin, apply_jump_hint_prefix
from .project_management_rendering import (
    ProjectInventoryCounts,
    configured_detail_text,
    configured_identity,
    configured_label,
    detail_text,
    hints_text,
    record_label,
    summary_text,
)

if TYPE_CHECKING:
    from sase.ace.tui.keymaps import ProjectsPaneKeymaps
    from sase.current_project import CurrentProject
    from sase.project_onboarding.configured import ConfiguredProject
    from textual.containers import Vertical as _MixinBase
else:
    _MixinBase = object


def _row_identity(row: ProjectRecordWire | ConfiguredProject) -> str:
    if isinstance(row, ProjectRecordWire):
        return row.project_name
    return configured_identity(row)


class ProjectListControllerMixin(PaneEntryJumpMixin, _MixinBase):
    """Coordinate the filterable project list and its detail panel."""

    if TYPE_CHECKING:
        _option_list_id: str
        _records: list[ProjectRecordWire]
        _filtered_records: list[ProjectRecordWire]
        _configured: tuple[ConfiguredProject, ...]
        _filtered_configured: list[ConfiguredProject]
        _configured_error: str
        _configured_keys: dict[str, str]
        _text_filter: str
        _status_message: str
        _marked_projects: set[str]
        _pending_force: tuple[tuple[str, ...], str] | None
        _inventory_counts: dict[str, ProjectInventoryCounts]
        _inventory_loading: bool
        _inventory_error: str
        _detail_debouncer: DetailPanelDebouncer | None
        _project_selection_guard: ProgrammaticSelectionGuard
        _session_state: ProjectsSessionState
        _current_project: CurrentProject | None
        _current_project_key: str | None
        _current_project_name: str | None
        _current_project_accent: str
        _current_project_loaded: bool
        _keymaps: ProjectsPaneKeymaps

        def action_default_project_action(self) -> None: ...

    def _visible_rows(self) -> list[ProjectRecordWire | ConfiguredProject]:
        """Return the painted rows: records first, then configured projects."""
        return [*self._filtered_records, *self._filtered_configured]

    def _apply_filters(self) -> None:
        previous_identities = [_row_identity(row) for row in self._visible_rows()]
        text_filter = self._text_filter.casefold().strip()
        rows: list[ProjectRecordWire] = []
        for record in self._records:
            if text_filter:
                haystack = " ".join(
                    (
                        record.project_name,
                        effective_project_name(record),
                        " ".join(record.aliases),
                        record.state,
                        record.vcs_kind or "",
                        record.workspace_dir or "",
                        " ".join(record.warnings),
                        " ".join(record.parse_warnings),
                    )
                ).casefold()
                if text_filter not in haystack:
                    continue
            rows.append(record)
        self._filtered_records = rows
        self._filtered_configured = [
            project
            for project in self._configured
            if text_filter
            in " ".join((project.name, *project.aliases, project.repo)).casefold()
        ]
        visible = self._visible_rows()
        # Rule 5: a rebuilt row set can strand hints (and, when the rows are no
        # longer the same projects, back-stack indices) from an active jump.
        self.invalidate_jump_hints(
            identities_changed=previous_identities
            != [_row_identity(row) for row in visible],
            target_count=len(visible),
        )

    def _create_options(self) -> list[Option]:
        rows = self._visible_rows()
        if not rows:
            message = (
                "No projects match the current search"
                if self._text_filter.strip()
                else "No projects yet — press "
                f"{key_display_name(self._keymaps.new_project)} to add or create one"
            )
            return [Option(Text(message, style="dim"), id="empty")]
        return [
            Option(self._jump_decorated_label(index, row), id=_row_identity(row))
            for index, row in enumerate(rows)
        ]

    def _jump_decorated_label(
        self, index: int, row: ProjectRecordWire | ConfiguredProject
    ) -> Text:
        label = (
            self._record_label(row)
            if isinstance(row, ProjectRecordWire)
            else configured_label(row)
        )
        hint = self.jump_hint_for(index)
        return label if hint is None else apply_jump_hint_prefix(label, hint)

    def _counts_for(self, record: ProjectRecordWire) -> ProjectInventoryCounts:
        return self._inventory_counts.get(
            record.project_name,
            ProjectInventoryCounts(),
        )

    def _record_label(self, record: ProjectRecordWire) -> Text:
        return record_label(
            record,
            self._marked_projects,
            self._counts_for(record),
            current_project_key=self._current_project_key,
            current_project_accent=self._current_project_accent,
        )

    def _summary_text(self) -> Text:
        return summary_text(
            self._records,
            self._text_filter,
            self._status_message,
            self._marked_projects,
            inventory_loading=self._inventory_loading,
            inventory_error=self._inventory_error,
            current_project_key=self._current_project_key,
            current_project_accent=self._current_project_accent,
            current_project_name=self._current_project_name,
            current_project_loaded=self._current_project_loaded,
            not_set_up=sum(p.status == "not_set_up" for p in self._configured),
            configured_error=self._configured_error,
        )

    def _hints_text(self) -> str:
        try:
            width = self.query_one("#projects-hints", Static).size.width
        except Exception:
            width = 0
        if width <= 0:
            # Widget sizes are populated by Textual's layout pass. The fallback
            # keeps the initial compose render useful before that cached size exists.
            width = 120
        return hints_text(
            self._marked_projects,
            self._keymaps,
            width=width,
            jump_active=self.jump_mode_active,
            jump_back=bool(self.jump_back_stack),
            show_new_project=bool(getattr(self, "_pending_show_project_key", None)),
            configured=self._selected_configured(),
        )

    def _jump_target_count(self) -> int:
        return len(self._visible_rows())

    def _jump_current_index(self) -> int | None:
        try:
            highlighted = self.query_one(
                f"#{self._option_list_id}", OptionList
            ).highlighted
        except Exception:
            return None
        if highlighted is None or not (0 <= highlighted < len(self._visible_rows())):
            return None
        return highlighted

    def _jump_select_index(self, index: int) -> None:
        rows = self._visible_rows()
        if not (0 <= index < len(rows)):
            return
        self._refresh_options(preferred_project=_row_identity(rows[index]))

    def _jump_repaint(self) -> None:
        self._refresh_options()

    def _refresh_options(self, *, preferred_project: str | None = None) -> None:
        try:
            option_list = self.query_one(f"#{self._option_list_id}", OptionList)
        except Exception:
            return
        if self._detail_debouncer is not None:
            self._detail_debouncer.cancel()
        current = (
            preferred_project
            or self._session_state.projects.identity
            or self._selected_project_name()
        )
        rows = self._visible_rows()
        if current and all(_row_identity(row) != current for row in rows):
            # A configured row that got registered continues as its record.
            current = self._configured_keys.get(current, current)
        self._project_selection_guard.clear()
        selected_index: int | None = None
        option_list.clear_options()
        for option in self._create_options():
            option_list.add_option(option)
        if rows:
            index = restore_selection_by_identity(
                rows,
                prior_identity=current,
                prior_visual_row=self._session_state.projects.row,
                identity_fn=_row_identity,
            )
            identity = _row_identity(rows[index])
            self._project_selection_guard.prepare(identity, index)
            option_list.highlighted = index
            selected_index = index
        else:
            option_list.highlighted = None
        self._record_project_bookmark(selected_index)
        self._update_summary()
        self._update_detail()
        self._refresh_hints()

    def _record_project_bookmark(self, index: int | None) -> None:
        rows = self._visible_rows()
        if index is None or not (0 <= index < len(rows)):
            if not self._records and not self._configured:
                self._session_state.projects.record(None, None)
            return
        self._session_state.projects.record(_row_identity(rows[index]), index)

    def _update_summary(self) -> None:
        try:
            self.query_one("#projects-summary", Static).update(self._summary_text())
        except Exception:
            pass

    def _refresh_hints(self) -> None:
        try:
            self.query_one("#projects-hints", Static).update(self._hints_text())
        except Exception:
            pass

    def _selected_row(self) -> ProjectRecordWire | ConfiguredProject | None:
        index = self._jump_current_index()
        return None if index is None else self._visible_rows()[index]

    def _selected_project_name(self) -> str | None:
        """Return the highlighted row's identity, whichever kind of row it is."""
        row = self._selected_row()
        return None if row is None else _row_identity(row)

    def _selected_record(self) -> ProjectRecordWire | None:
        row = self._selected_row()
        return row if isinstance(row, ProjectRecordWire) else None

    def _selected_configured(self) -> ConfiguredProject | None:
        row = self._selected_row()
        return None if isinstance(row, ProjectRecordWire) else row

    def _no_record_status(self) -> str:
        """Say why an action that needs a project record cannot run."""
        project = self._selected_configured()
        if project is None:
            return "No project selected"
        if project.error:
            return f"+{project.name} cannot be set up; see Details for the fix"
        return f"+{project.name} is not set up here; press Enter to set it up"

    def _marked_records(self) -> list[ProjectRecordWire]:
        return [
            record
            for record in self._records
            if record.project_name in self._marked_projects
        ]

    def _records_for_names(
        self, project_names: Sequence[str]
    ) -> list[ProjectRecordWire]:
        requested = set(project_names)
        return [record for record in self._records if record.project_name in requested]

    def _target_records(self) -> list[ProjectRecordWire]:
        if self._marked_projects:
            records = self._marked_records()
            if records:
                return records
            self._marked_projects.clear()
            self._pending_force = None
            self._set_status("No marked projects remain")
            self._refresh_options()
            return []

        record = self._selected_record()
        if record is None:
            self._set_status(self._no_record_status())
            return []
        return [record]

    def _prune_stale_marked_projects(self) -> None:
        if not self._marked_projects:
            return
        live_projects = {record.project_name for record in self._records}
        stale = self._marked_projects - live_projects
        if stale:
            self._marked_projects -= stale
            if self._pending_force is not None:
                project_names, state = self._pending_force
                live_pending = tuple(
                    project for project in project_names if project in live_projects
                )
                self._pending_force = (live_pending, state) if live_pending else None

    def _advance_mark_selection(self, highlighted: int) -> str | None:
        if not self._filtered_records:
            return None
        next_index = (highlighted + 1) % len(self._filtered_records)
        return self._filtered_records[next_index].project_name

    def _detail_text(self, record: ProjectRecordWire | None) -> Text:
        counts = self._counts_for(record) if record is not None else None
        return detail_text(
            record,
            self._marked_projects,
            counts,
            current_project=self._current_project,
            current_project_key=self._current_project_key,
            current_project_accent=self._current_project_accent,
        )

    def _update_detail(self) -> None:
        project = self._selected_configured()
        try:
            self.query_one("#projects-detail", Static).update(
                self._detail_text(self._selected_record())
                if project is None
                else configured_detail_text(project)
            )
        except Exception:
            pass

    def _schedule_detail_update(self) -> None:
        if self._detail_debouncer is None:
            self._update_detail()
            return
        self._detail_debouncer.schedule(self._update_detail)

    def _set_status(self, message: str) -> None:
        self._status_message = message
        self._update_summary()

    def _preferred_project_after_filter(self) -> str | None:
        """Hook for hosts that want a preferred row after a filter keystroke."""
        return None

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id != "projects-filter":
            return
        self._text_filter = event.value
        self._apply_filters()
        self._refresh_options(preferred_project=self._preferred_project_after_filter())

    def on_input_submitted(self, _event: Input.Submitted) -> None:
        self.query_one(f"#{self._option_list_id}", OptionList).focus()
        self.action_default_project_action()
        note_scoped_key(self, "default_project_action")

    def on_option_list_option_highlighted(
        self, event: OptionList.OptionHighlighted
    ) -> None:
        if event.option is None or event.option.id is None:
            return
        identity = str(event.option.id)
        try:
            option_list = self.query_one(f"#{self._option_list_id}", OptionList)
            highlighted = option_list.highlighted
        except Exception:
            return
        rows = self._visible_rows()
        if highlighted is None or not (0 <= highlighted < len(rows)):
            return
        current_identity = _row_identity(rows[highlighted])
        if identity != current_identity or self._project_selection_guard.should_ignore(
            identity,
            highlighted,
            current_identity=current_identity,
            current_row=highlighted,
        ):
            return
        self._record_project_bookmark(highlighted)
        self._schedule_detail_update()
        if self._filtered_configured:
            self._refresh_hints()

    def on_option_list_option_selected(self, _event: OptionList.OptionSelected) -> None:
        self.action_default_project_action()
        note_scoped_key(self, "default_project_action")

    def action_toggle_project_mark(self) -> None:
        record = self._selected_record()
        if record is None:
            self._set_status(self._no_record_status())
            return

        if record.project_name in self._marked_projects:
            self._marked_projects.remove(record.project_name)
        else:
            self._marked_projects.add(record.project_name)

        try:
            option_list = self.query_one(f"#{self._option_list_id}", OptionList)
            highlighted = option_list.highlighted
        except Exception:
            highlighted = None
        preferred = (
            self._advance_mark_selection(highlighted)
            if highlighted is not None
            else record.project_name
        )
        self._set_status(f"Marked {len(self._marked_projects)} project(s)")
        self._refresh_options(preferred_project=preferred)

    def action_clear_project_marks(self) -> None:
        if not self._marked_projects:
            self._set_status("No marks to clear")
            self.notify("No marks to clear", severity="warning")
            return

        count = len(self._marked_projects)
        self._marked_projects.clear()
        self._pending_force = None
        self._set_status(f"Cleared {count} mark(s)")
        self._refresh_options()
        self.notify(f"Cleared {count} mark(s)")


__all__ = ["ProjectListControllerMixin"]
