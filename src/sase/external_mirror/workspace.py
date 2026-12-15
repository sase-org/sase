"""Local workspace preconditions shared by the external mirror jobs.

A project can stay enabled after its workspace directory is gone (a renamed or
moved repo, for example). Both mirror jobs check for that before resolving a
VCS provider, so the pass becomes a quiet degraded no-op that names the fix
instead of a ``VCSProviderNotFoundError`` traceback on every scheduled tick.
"""

from __future__ import annotations

from pathlib import Path

#: Degraded/no-op reason for a project whose workspace directory is missing.
#: Distinct from ``missing_target_workspace`` (a blank ``target.workspace_dir``)
#: and from ``sase patch sync-external``'s ``missing_workspace`` (a blank
#: ``WORKSPACE_DIR``).
WORKSPACE_NOT_FOUND = "workspace_not_found"


def workspace_not_found_detail(workspace_dir: str, *, project: str) -> str | None:
    """Explain why *workspace_dir* cannot host a mirror pass, else ``None``.

    *project* is the name the fix hint tells the user to disable.
    """
    path = Path(workspace_dir)
    try:
        path = path.expanduser()
    except RuntimeError:
        pass
    if path.is_dir():
        return None
    return (
        f"workspace directory {path} does not exist; correct the project's "
        f"WORKSPACE_DIR or run `sase project disable {project}`"
    )


__all__ = ["WORKSPACE_NOT_FOUND", "workspace_not_found_detail"]
