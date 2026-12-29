"""Open the New Project wizard at Review for one configured project.

The repository, name, and aliases already come from the user's config, so this
path never visits Source: leaving Configure closes the wizard.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from sase.project_onboarding import (
    CandidateInputs,
    Preferences,
    load_candidate_inputs,
)
from sase.project_onboarding.configured import AddRepoResolver, ConfiguredProject
from sase.workspace_provider import WorkflowMetadata

from .new_project_configure import NewProjectConfigure
from .new_project_configure_model import (
    ConfigureDraft,
    check_identity,
    plan_configure_display,
)
from .new_project_review import NewProjectReview
from .new_project_source_model import SourceRow

if TYPE_CHECKING:
    from textual.widget import Widget as _MixinBase

    from .new_project_state import NewProjectStateMachine
else:
    _MixinBase = object


class NewProjectConfiguredSetupMixin(_MixinBase):
    """Plan one configured project straight into Review."""

    if TYPE_CHECKING:
        is_mounted: bool
        _active_target: dict[str, object]
        _add_resolver: AddRepoResolver
        _local_plan: dict[str, object]
        _local_plan_draft: ConfigureDraft | None
        _observed_facts: dict[str, object]
        _setup_project: ConfiguredProject | None
        _state: NewProjectStateMachine

        def query_one(self, *args: Any, **kwargs: Any) -> Any: ...
        def _configure_providers(
            self,
            metadata: Sequence[WorkflowMetadata],
            preferences: Preferences,
            inputs: Mapping[str, CandidateInputs],
        ) -> None: ...
        def _seed_configure_from_row(
            self, row: SourceRow, *, preserve: bool
        ) -> None: ...
        def _show_stage(self, stage: str) -> None: ...

    def _show_configured_loading(self, project: ConfiguredProject) -> None:
        self._state.to_review()
        self._show_stage("review")
        review = self.query_one(NewProjectReview)
        review.show_loading(f"Reading the plan for +{project.name}…")
        review.query_one("#new-project-review-back").focus()

    async def _load_configured_setup(
        self,
        metadata: Sequence[WorkflowMetadata],
        preferences: Preferences,
        config_error: str,
    ) -> None:
        """Re-read the chosen entry, then submit its exact plan to Review."""
        assert self._setup_project is not None
        name = self._setup_project.name
        project = next((p for p in self._add_resolver.projects if p.name == name), None)
        if project is None or project.parsed is None or project.error:
            self.query_one(NewProjectReview).set_error(
                config_error
                or (project.error if project else "")
                or f"+{name} is no longer in your SASE config. Close this and reload."
            )
            return
        parsed = project.parsed
        self._setup_project = project
        inputs = await asyncio.to_thread(_cached_inputs, parsed.workflow_type)
        if not self.is_mounted:
            return
        self._configure_providers(metadata, preferences, inputs)
        row = SourceRow(
            row_id=f"configured:{parsed.identity_key}",
            group="configured",
            display=parsed.display,
            ref=parsed.ref,
            data={"parsed": parsed},
        )
        self._state.selected = row
        self._seed_configure_from_row(row, preserve=False)
        draft = self._state.draft or ConfigureDraft(name=project.name)
        review = self.query_one(NewProjectReview)
        try:
            document = await asyncio.to_thread(
                plan_configure_display,
                dict(self._active_target),
                draft,
                dict(self._observed_facts),
            )
        except Exception as error:
            if self.is_mounted:
                review.set_error(str(error) or type(error).__name__)
            return
        if not self.is_mounted or self._state.stage != "review":
            return
        self._local_plan = document
        self._local_plan_draft = draft
        self.query_one(NewProjectConfigure).set_source(
            row, draft, document, check_identity(document)
        )
        review.start_check(document)


def _cached_inputs(workflow_type: str) -> dict[str, CandidateInputs]:
    """Read local project facts only; Review runs the authoritative check."""
    try:
        return {workflow_type: load_candidate_inputs(workflow_type, cache_only=True)}
    except Exception:
        return {}


__all__ = ["NewProjectConfiguredSetupMixin"]
