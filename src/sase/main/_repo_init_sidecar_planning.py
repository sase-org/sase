"""Sidecar and legacy SDD store planning for ``sase repo init``."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from sase._linked_repo_config import (
    AGENTS_SIDECAR_ROLE,
    ATTACHMENTS_PRIVATE_SIDECAR_ROLE,
    ATTACHMENTS_SIDECAR_ROLE,
)
from sase.sdd._sidecar_bare import is_bare_sidecar_clone

from .init_plan import InitAction

if TYPE_CHECKING:
    from sase.sdd._sidecar_init import SidecarInitSpec


#: Sidecar roles whose missing remotes are advisory (a warning, no action)
#: rather than planner drift. The planner and the non-interactive runner
#: must use the same predicate so they cannot disagree.
_ADVISORY_MISSING_SIDECAR_ROLES = frozenset({ATTACHMENTS_PRIVATE_SIDECAR_ROLE})


def sidecar_missing_is_drift(role: str) -> bool:
    """Return whether a missing sidecar remote is planner drift.

    ``attachments-private`` is advisory. Every other configured sidecar,
    including agents and public attachments, needs a terminal to create.
    """
    return role not in _ADVISORY_MISSING_SIDECAR_ROLES


def plan_legacy_store_actions(
    project_root: Path,
) -> tuple[list[InitAction], list[str]]:
    """Plan file initialization for the legacy SDD store."""

    from sase.sdd.files import plan_sdd_init_actions
    from sase.sdd.store import resolve_sdd_dir

    sdd_root = Path(resolve_sdd_dir(project_root, 1))
    actions = [
        InitAction(
            path=action.path,
            operation=action.operation,
            detail=action.detail,
            new_content=action.new_content,
        )
        for action in plan_sdd_init_actions(str(sdd_root))
    ]
    return actions, []


def plan_sidecar_actions(
    project_root: Path,
    specs: tuple[SidecarInitSpec, ...],
    recorded_roles: frozenset[str],
) -> tuple[list[InitAction], list[str], bool]:
    """Plan provider connection and guide-file actions for sidecars."""

    from sase.sdd._sidecar_init import (
        resolve_sidecar_clone_root,
        unresolved_project_key_message,
    )
    from sase.sdd.files import plan_sdd_sidecar_init_actions

    actions: list[InitAction] = []
    warnings: list[str] = []
    requires_tty = False
    roots: dict[str, Path] = {}
    for spec in specs:
        root = resolve_sidecar_clone_root(project_root, spec.role)
        if root is None:
            warnings.append(
                f"skipped {spec.role} sidecar planning: "
                f"{unresolved_project_key_message(project_root, role=spec.role)}"
            )
            continue
        roots[spec.role] = root
        clone_exists = (root / ".git").is_dir() or is_bare_sidecar_clone(root)
        needs_connection = not clone_exists and spec.role not in recorded_roles
        if needs_connection and not sidecar_missing_is_drift(spec.role):
            warnings.append(
                "optional private attachment store attachments-private is not set up; "
                "attachments stay local-only — run `sase repo init` to create it"
            )
            continue
        if needs_connection:
            requires_tty = True
            detail = f"create or connect the provider {spec.role} sidecar repository"
            if spec.role in (
                AGENTS_SIDECAR_ROLE,
                ATTACHMENTS_SIDECAR_ROLE,
                ATTACHMENTS_PRIVATE_SIDECAR_ROLE,
            ):
                detail += (
                    f" with {spec.visibility} visibility at the "
                    "machine-level hidden path"
                )
            actions.append(
                InitAction(
                    path=root,
                    operation="create",
                    detail=detail,
                )
            )
        if spec.role in {ATTACHMENTS_SIDECAR_ROLE, ATTACHMENTS_PRIVATE_SIDECAR_ROLE}:
            # The bare object stores have no guide files to plan.
            continue
        if clone_exists or needs_connection:
            actions.extend(
                InitAction(
                    path=action.path,
                    operation=action.operation,
                    detail=action.detail,
                    new_content=action.new_content,
                )
                for action in plan_sdd_sidecar_init_actions(
                    spec.role,
                    root,
                    description=spec.description,
                )
            )
    plans_root = roots.get("plans")
    beads_root = roots.get("beads")
    if (
        plans_root is not None
        and beads_root is not None
        and "beads" not in recorded_roles
        and (plans_root / "beads").is_dir()
    ):
        actions.append(
            InitAction(
                path=beads_root,
                operation="update",
                detail="adopt bead state from the plans sidecar",
            )
        )
    return actions, warnings, requires_tty
