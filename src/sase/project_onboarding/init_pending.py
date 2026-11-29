"""Init-pending detection for ``sase project show`` (read-only)."""

from __future__ import annotations

from pathlib import Path


def is_project_init_pending(project_key: str, workspace_dir: str = "") -> bool:
    """Return whether *project_key* still needs ``sase init``.

    True when the onboarding journal records ``init_pending`` for the project,
    or when the primary checkout is SASE-managed but carries no materialized
    SDD store record. Never writes journals or store records.
    """

    if not project_key:
        return False
    try:
        from sase.project_onboarding.journal import is_init_pending_for_project

        if is_init_pending_for_project(project_key):
            return True
    except Exception:
        pass
    if not workspace_dir or workspace_dir == "-":
        return False
    try:
        checkout = Path(workspace_dir).expanduser()
        if not checkout.is_dir():
            return False
        from sase.sdd.store import sdd_store_connected

        if sdd_store_connected(checkout) is not False:
            return False
        from sase.project_management import project_management_status

        status = project_management_status(checkout / "sase" / "sase.yml")
        return bool(status.valid and status.is_sase_managed)
    except Exception:
        return False


__all__ = ["is_project_init_pending"]
