"""Resolve a finalizer run's storage project key from its host bindings."""

from __future__ import annotations

from pathlib import Path

from sase.agent.launch_project import bound_launch_project_key
from sase.core.paths import is_valid_sase_project_name, sase_projects_dir


def resolve_finalizer_project_key(root: Path) -> str | None:
    """Prefer the run's artifact owner, then its project file, then its checkout."""
    key = bound_launch_project_key(root)
    if key is not None:
        return key
    try:
        from sase.ace.patch.project_spec_path import preferred_project_spec_path
        from sase.llm_provider.commit_finalizer_config import (
            resolve_finalizer_project_dir,
        )
        from sase.project_aliases import resolve_project_alias_ref
        from sase.workspace_provider.marker import find_marker_from_cwd

        found = find_marker_from_cwd(resolve_finalizer_project_dir())
        if found is None:
            return None
        name = found[1].project_name.strip()
        if not name or not is_valid_sase_project_name(name):
            return None
        project = resolve_project_alias_ref(name) or name
        if not is_valid_sase_project_name(project):
            return None
        spec = Path(
            preferred_project_spec_path(str(sase_projects_dir() / project), project)
        )
        return project if spec.is_file() else None
    except Exception:
        return None


__all__ = ["resolve_finalizer_project_key"]
