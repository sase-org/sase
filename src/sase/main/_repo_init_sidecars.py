"""Sidecar initialization for ``sase repo init``.

Planning, creation confirmations, and public attachments gating live in the
``_repo_init_sidecar_*`` modules; the planners are re-exported here.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import sys
from typing import TYPE_CHECKING, TextIO

from sase._linked_repo_config import (
    AGENTS_SIDECAR_ROLE,
    ATTACHMENTS_PRIVATE_SIDECAR_ROLE,
    ATTACHMENTS_SIDECAR_ROLE,
)
from sase.sdd._sidecar_bare import is_bare_sidecar_clone

from ._repo_init_sidecar_attachments import (
    SidecarOutcome,
    deferred_public_attachments_spec,
    verify_beads_public_for_attachments,
)
from ._repo_init_sidecar_planning import (
    plan_legacy_store_actions,
    plan_sidecar_actions,
    sidecar_missing_is_drift,
)
from ._repo_init_sidecar_prompts import (
    confirm_sidecar_creation,
    prompt_public_attachments_creation,
)

if TYPE_CHECKING:
    from sase.sdd._sidecar_init import SidecarInitSpec
    from sase.sdd._sidecar_visibility import (
        PrimaryRepoVisibility,
        SidecarVisibilityPolicy,
    )

__all__ = [
    "plan_legacy_store_actions",
    "plan_sidecar_actions",
    "run_configured_sidecars",
    "run_legacy_store_init",
    "run_materialized_sidecars",
]


#: Hidden sidecar roles whose absence never blocks ``sase repo init``: a
#: declined or missing role simply continues init without that sidecar.
_OPTIONAL_HIDDEN_SIDECAR_ROLES = frozenset(
    {
        AGENTS_SIDECAR_ROLE,
        ATTACHMENTS_SIDECAR_ROLE,
        ATTACHMENTS_PRIVATE_SIDECAR_ROLE,
    }
)


def run_configured_sidecars(
    args: argparse.Namespace,
    project_root: Path,
    specs: tuple[SidecarInitSpec, ...],
    *,
    visibility_policy: SidecarVisibilityPolicy | None = None,
    primary_visibility: PrimaryRepoVisibility | None = None,
) -> int:
    """Create or connect provider-managed sidecars and initialize their files."""

    from sase.sdd._sidecar_init import initialize_sidecars, preflight_sidecars
    from sase.sdd._sidecar_visibility import format_visibility_notes
    from sase.sdd.store import SddMaterializationError

    authorizations: dict[str, bool] = {}
    preflights = preflight_sidecars(project_root, 1, specs)
    for preflight in preflights.values():
        if preflight.status == "unavailable":
            detail = preflight.message or (
                f"could not verify {preflight.provider} sidecar repository {preflight.repo}"
            )
            raise SddMaterializationError(detail)
        if preflight.status not in {"found", "not_found"}:
            raise SddMaterializationError(
                "The workspace provider returned an invalid sidecar preflight "
                "result. Update the provider plugin and rerun `sase repo init`."
            )

    selected_roles = {spec.role for spec in specs}
    missing = {
        role: preflight
        for role, preflight in preflights.items()
        if preflight.status == "not_found"
    }
    if (
        visibility_policy is not None
        and primary_visibility is not None
        and missing
        and (visibility_policy.forced_roles or visibility_policy.dropped_roles)
    ):
        for line in format_visibility_notes(visibility_policy, primary_visibility):
            print(line, file=sys.stderr)
    stdin: TextIO = getattr(args, "_init_stdin", None) or sys.stdin
    is_tty = stdin.isatty()
    if missing and getattr(args, "onboarding", False) and not is_tty:
        deferred = list(getattr(args, "_init_deferred", ()))
        deferred_document_roles = False
        for role, preflight in missing.items():
            print(
                f"warning: {preflight.provider} sidecar repository "
                f"{preflight.repo} is missing; run `sase repo init` "
                "interactively to create it",
                file=sys.stderr,
            )
            if sidecar_missing_is_drift(role):
                deferred.append(
                    f"{preflight.provider} sidecar repository {preflight.repo}"
                )
            if role in _OPTIONAL_HIDDEN_SIDECAR_ROLES:
                selected_roles.discard(role)
            else:
                deferred_document_roles = True
        if deferred:
            args._init_deferred = tuple(deferred)
        if deferred_document_roles:
            return 0

    spec_by_role = {spec.role: spec for spec in specs}
    deferred_attachments = deferred_public_attachments_spec(
        spec_by_role.get(ATTACHMENTS_SIDECAR_ROLE),
        preflights.get(ATTACHMENTS_SIDECAR_ROLE),
        selected_roles=selected_roles,
        is_tty=is_tty,
    )
    if deferred_attachments is not None:
        selected_roles.discard(ATTACHMENTS_SIDECAR_ROLE)

    for role, preflight in preflights.items():
        if preflight.status == "not_found":
            if role not in selected_roles:
                continue
            if not confirm_sidecar_creation(args, role, preflight):
                if role in _OPTIONAL_HIDDEN_SIDECAR_ROLES:
                    selected_roles.discard(role)
                    continue
                return 1
            authorizations[role] = True

    publish_changes = not getattr(args, "no_commit", False)
    selected_specs = tuple(spec for spec in specs if spec.role in selected_roles)
    outcome: SidecarOutcome | None = None
    if selected_specs:
        outcome = initialize_sidecars(
            project_root,
            1,
            selected_specs,
            creation_authorized=authorizations,
            publish_sidecar_changes=publish_changes,
        )
        for spec in selected_specs:
            print(_initialized_sidecar_path(outcome.roots[spec.role], spec.role))

    if deferred_attachments is None:
        return 0

    if not verify_beads_public_for_attachments(
        selected_specs=selected_specs,
        outcome=outcome,
    ):
        return 0
    if not prompt_public_attachments_creation(
        args, preflights[ATTACHMENTS_SIDECAR_ROLE]
    ):
        return 0
    attachments_outcome = initialize_sidecars(
        project_root,
        1,
        (deferred_attachments,),
        creation_authorized={ATTACHMENTS_SIDECAR_ROLE: True},
        publish_sidecar_changes=publish_changes,
    )
    print(
        _initialized_sidecar_path(
            attachments_outcome.roots[ATTACHMENTS_SIDECAR_ROLE],
            ATTACHMENTS_SIDECAR_ROLE,
        )
    )
    return 0


def run_materialized_sidecars(
    project_root: Path,
    specs: tuple[SidecarInitSpec, ...],
    recorded_roles: frozenset[str],
    *,
    publish_sidecar_changes: bool = True,
) -> int:
    """Initialize sidecars already materialized in the compatibility layout."""

    from sase.sdd._sidecar_init import (
        initialize_materialized_sidecars,
        sidecar_clone_root,
    )
    from sase.sdd.store import SddMaterializationError

    materialized: list[SidecarInitSpec] = []
    for spec in specs:
        root = sidecar_clone_root(project_root, spec.role)
        if (root / ".git").is_dir() or is_bare_sidecar_clone(root):
            materialized.append(spec)
        elif spec.role not in recorded_roles:
            raise SddMaterializationError(
                f"configured {spec.role} sidecar is not materialized at {root}; "
                "rerun `sase repo init` with the repository's workspace provider"
            )
    roots = initialize_materialized_sidecars(
        project_root,
        materialized,
        publish_sidecar_changes=publish_sidecar_changes,
    )
    for spec in materialized:
        print(_initialized_sidecar_path(roots[spec.role], spec.role))
    return 0


def _initialized_sidecar_path(root: Path, role: str) -> Path:
    """Return the init echo path for one sidecar root.

    The attachment stores are bare object stores with no README, so init
    prints the bare clone path itself.
    """

    if role in {ATTACHMENTS_SIDECAR_ROLE, ATTACHMENTS_PRIVATE_SIDECAR_ROLE}:
        return root
    return root / "README.md"


def run_legacy_store_init(project_root: Path) -> int:
    """Initialize the legacy local or in-tree SDD store."""

    from sase.sdd.files import ensure_sdd_initialized, expected_sdd_readme
    from sase.sdd.store import materialize_sdd_store

    store = materialize_sdd_store(
        project_root,
        1,
        sdd_creation_authorized=False,
    )
    ensure_sdd_initialized(store.sdd_dir)
    print(expected_sdd_readme(str(store.sdd_dir)).path)
    return 0
