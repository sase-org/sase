"""Resolve the project a run was launched for, independent of its directory."""

from __future__ import annotations

import os
from pathlib import Path

from sase.core.paths import is_valid_sase_project_name, sase_projects_dir


def bound_launch_project_key(artifacts_root: Path | None) -> str | None:
    """Return the project key a run's launch state names, or ``None``.

    The owner of the run's artifacts directory wins over its project file. A
    process outside any run has neither.
    """
    return launch_project_key_for_paths(
        artifacts_root, os.environ.get("SASE_AGENT_PROJECT_FILE")
    )


def launch_project_key_for_paths(
    artifacts_root: Path | None, project_file: str | None
) -> str | None:
    """Resolve a specific agent's launch binding without consulting our own run."""
    if artifacts_root is not None:
        try:
            relative = (
                artifacts_root.expanduser()
                .resolve()
                .relative_to(sase_projects_dir().resolve())
            )
            if len(relative.parts) > 1 and relative.parts[1] == "artifacts":
                return relative.parts[0]
        except (OSError, RuntimeError, ValueError):
            pass
    project_file = (project_file or "").strip()
    if project_file:
        parent = Path(project_file).expanduser().resolve().parent.name
        if is_valid_sase_project_name(parent):
            return parent
    return None


def run_artifacts_root() -> Path | None:
    """Return the current run's artifacts directory, if there is a run."""
    artifacts_dir = (os.environ.get("SASE_ARTIFACTS_DIR") or "").strip()
    return Path(artifacts_dir) if artifacts_dir else None


def resolve_launch_project_key(cwd: Path) -> str | None:
    """Return the key of the project the current process works for.

    An agent keeps the project it was launched for wherever it changes
    directory to. Only a process outside any run falls back to *cwd*.
    """
    key = bound_launch_project_key(run_artifacts_root())
    if key is not None:
        return key
    # Lazy: the glossary catalog imports the memory package.
    from sase.macro._glossary_catalog_projects import (
        glossary_project_record_for_workspace,
    )
    from sase.macro.glossary_catalog import enabled_project_records

    record = glossary_project_record_for_workspace(cwd, enabled_project_records(None))
    return None if record is None else record.project_name


__all__ = [
    "bound_launch_project_key",
    "launch_project_key_for_paths",
    "resolve_launch_project_key",
    "run_artifacts_root",
]
