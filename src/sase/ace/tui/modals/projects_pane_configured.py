"""Configured projects this machine has not registered, as Projects rows.

These rows come from the user's ``projects`` config rather than a ProjectSpec,
so they stay :class:`ConfiguredProject` values and never pose as project
records. Record actions find no record under them and only say why.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from textual.worker import Worker, WorkerState

from sase.core.project_lifecycle_wire import ProjectRecordWire

from .project_management_actions import ProjectManagementActionsMixin
from .project_management_rendering import configured_identity

if TYPE_CHECKING:
    from sase.project_onboarding.configured import ConfiguredProject

    from .config_center_session import ProjectsSessionState

_CONFIGURED_LOAD_GROUP = "configured-projects"


def _load_unregistered(
    records: Sequence[ProjectRecordWire],
) -> tuple[ConfiguredProject, ...]:
    """Read the user config and keep what *records* does not already cover."""
    from sase.project_onboarding.configured import load_configured_projects

    return tuple(
        project
        for project in load_configured_projects(records)
        if project.status == "not_set_up" or project.error
    )


class ProjectsPaneConfiguredMixin(ProjectManagementActionsMixin):
    """Load configured rows off-thread and set one up on Enter."""

    if TYPE_CHECKING:
        _configured: tuple[ConfiguredProject, ...]
        _configured_error: str
        _configured_keys: dict[str, str]
        _configured_worker: Worker[Any] | None
        _session_state: ProjectsSessionState
        is_mounted: bool

        def _apply_filters(self) -> None: ...
        def _selected_configured(self) -> ConfiguredProject | None: ...
        def _open_new_project_wizard(
            self, setup_project: ConfiguredProject | None = None
        ) -> None: ...
        def _update_summary(self) -> None: ...

    def _start_configured_load(self) -> None:
        """Match the config against the records this pane is showing."""
        records = tuple(self._records)
        self._configured_worker = self.run_worker(
            lambda: _load_unregistered(records),
            thread=True,
            exclusive=True,
            exit_on_error=False,
            group=_CONFIGURED_LOAD_GROUP,
        )

    def _set_configured(self, projects: Sequence[ConfiguredProject]) -> None:
        self._configured = tuple(projects)
        self._session_state.configured_projects = self._configured
        self._configured_keys.update(
            (configured_identity(project), project.project_key)
            for project in self._configured
            if project.project_key
        )

    def _prune_registered_configured(self) -> None:
        """Drop rows a record reload just covered, before the config rematch."""
        live = {record.project_name for record in self._records}
        self._set_configured(
            [
                project
                for project in self._configured
                if project.status != "not_set_up" or project.project_key not in live
            ]
        )

    def _apply_configured_load(self, event: Worker.StateChanged) -> None:
        if event.state == WorkerState.ERROR:
            self._configured_error = str(event.worker.error or "load failed")
            self._update_summary()
            return
        if event.state != WorkerState.SUCCESS:
            return
        self._configured_error = ""
        selected = self._selected_project_name()
        self._set_configured(event.worker.result or ())
        self._apply_filters()
        self._refresh_options(preferred_project=selected)

    def action_default_project_action(self) -> None:
        project = self._selected_configured()
        if project is None:
            super().action_default_project_action()
        elif project.error:
            self._set_status(f"+{project.name} cannot be set up")
            self.notify(project.error, severity="error")
        else:
            self._open_new_project_wizard(project)


__all__ = ["ProjectsPaneConfiguredMixin"]
