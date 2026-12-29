"""Shared helpers for CWD-based agent launches."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sase.agent.launch_validation import internal_agent_name_bypass_enabled
from sase.core.paths import sase_projects_dir

if TYPE_CHECKING:
    from sase.history.prompt_store import PromptOrigin


@dataclass(frozen=True)
class LaunchHistoryRecorder:
    """One launch's ingress-owned history text plus its write-time origin.

    Every branch of a launch records through this recorder, so a submission
    that fans out (swarm members, ``%r:N`` slots, ``---`` segments,
    ``launch_units``) records the canonical submitted text exactly once
    instead of each branch recording its own rewritten text.
    """

    text: str
    origin: PromptOrigin | None
    allow_short: bool = False

    def record_submitted(self) -> None:
        """Record the submitted text as a successful launch."""
        from sase.history.prompt import add_or_update_prompt

        add_or_update_prompt(
            self.text, allow_short=self.allow_short, origin=self.origin
        )

    def record_failed(self) -> None:
        """Record the submitted text as a failed launch (recoverable)."""
        from sase.history.prompt import (
            record_failed_launch_prompt as record_interactive_failed_launch,
        )

        record_interactive_failed_launch(self.text, origin=self.origin)


@dataclass(frozen=True)
class _KnownProjectVcsLaunchRef:
    workflow_type: str
    ref: str
    workspace_dir: str
    project_file: str


def internal_agent_name_bypass_for_launch(
    extra_env: dict[str, str] | None,
    segment_extra_env: Sequence[dict[str, str] | None] | None = None,
) -> bool:
    if internal_agent_name_bypass_enabled(extra_env):
        return True
    if segment_extra_env is None:
        return False
    return all(internal_agent_name_bypass_enabled(env) for env in segment_extra_env)


_PLANNED_AGENT_NAME_ENV = "SASE_AGENT_PLANNED_NAME"


def _future_agent_artifacts_dir(*, project_name: str, timestamp: str) -> str:
    from sase.artifacts import convert_timestamp_to_artifacts_format
    from sase.core.agent_artifact_paths import canonical_agent_artifact_path

    return str(
        canonical_agent_artifact_path(
            project_name,
            "ace-run",
            convert_timestamp_to_artifacts_format(timestamp),
        )
    )


def plan_single_agent_name(
    query: str,
    extra_env: dict[str, str] | None,
    *,
    project_name: str,
    timestamp: str,
) -> tuple[dict[str, str] | None, Any | None]:
    """Allocate a parent-side agent name for a single-prompt launch.

    Returns ``extra_env`` augmented with ``SASE_AGENT_PLANNED_NAME`` when the
    name is safely knowable in the parent (explicit ``%id:`` or
    unambiguous auto-allocation). Leaves *extra_env* unchanged when the
    caller already chose a name, or when the prompt's name depends on
    macro expansion that only the child can perform.
    """
    if extra_env and _PLANNED_AGENT_NAME_ENV in extra_env:
        return extra_env, None

    from sase.agent.multi_prompt_references import PlannedNameAllocator

    allocator = PlannedNameAllocator()
    planned_name, _ = allocator.planned_name_for_prompt(
        query,
        artifacts_dir=_future_agent_artifacts_dir(
            project_name=project_name,
            timestamp=timestamp,
        ),
    )
    if planned_name is None:
        return extra_env, allocator

    augmented = dict(extra_env or {})
    augmented[_PLANNED_AGENT_NAME_ENV] = planned_name
    return augmented, allocator


def resolve_known_project_vcs_launch_ref(
    prompt: str,
) -> _KnownProjectVcsLaunchRef | None:
    """Locate a registered or configured project without enabling or cloning it."""
    from pathlib import Path

    from sase.agent.launch_projects import extract_known_project_vcs_launch_ref
    from sase.macro._parsing import resolve_known_project_ref
    from sase.macro.loader import get_known_project_workspaces

    from sase.ace.patch.project_spec_path import preferred_project_spec_path
    from sase.agent.launch_configured import prompt_projects

    configured = next(prompt_projects([prompt]), None)
    if configured and configured.parsed and not configured.error:
        key = configured.project_key
        return _KnownProjectVcsLaunchRef(
            workflow_type=configured.parsed.workflow_type,
            ref=key,
            workspace_dir=configured.parsed.checkout_dir,
            project_file=preferred_project_spec_path(
                str(sase_projects_dir() / key), key
            ),
        )
    known_ref = extract_known_project_vcs_launch_ref(prompt)
    if known_ref is None:
        return None

    workflow_type, ref = known_ref
    known_projects = get_known_project_workspaces()
    project_name = resolve_known_project_ref(ref, known_projects)
    if project_name is None:
        return None
    workspace_dir = known_projects.get(project_name)
    if workspace_dir is None:
        return None

    project_dir = sase_projects_dir() / project_name
    project_file = Path(preferred_project_spec_path(str(project_dir), project_name))
    return _KnownProjectVcsLaunchRef(
        workflow_type=workflow_type,
        ref=project_name,
        workspace_dir=str(workspace_dir),
        project_file=str(project_file),
    )
