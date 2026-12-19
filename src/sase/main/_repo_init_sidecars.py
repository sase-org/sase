"""Sidecar planning, initialization, and confirmation for ``sase repo init``."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from pathlib import Path
import sys
from typing import TYPE_CHECKING, Protocol, TextIO

from sase._interruptions import PublicationDrainTimedOut
from sase._linked_repo_config import (
    AGENTS_SIDECAR_ROLE,
    ATTACHMENTS_PRIVATE_SIDECAR_ROLE,
    ATTACHMENTS_SIDECAR_ROLE,
    BEADS_SIDECAR_ROLE,
)
from sase.sdd._sidecar_bare import is_bare_sidecar_clone

from .init_plan import InitAction

if TYPE_CHECKING:
    from sase.sdd._sidecar_init import SidecarInitSpec
    from sase.sdd._sidecar_visibility import (
        PrimaryRepoVisibility,
        SidecarVisibilityPolicy,
    )
    from sase.sdd._store_types import SddStoreRecord
    from sase.workspace_provider import SddSidecarPreflight


class _SidecarOutcome(Protocol):
    @property
    def record(self) -> SddStoreRecord | None: ...

    @property
    def roots(self) -> Mapping[str, Path]: ...


#: Hidden sidecar roles whose absence never blocks ``sase repo init``: a
#: declined or missing role simply continues init without that sidecar.
_OPTIONAL_HIDDEN_SIDECAR_ROLES = frozenset(
    {
        AGENTS_SIDECAR_ROLE,
        ATTACHMENTS_SIDECAR_ROLE,
        ATTACHMENTS_PRIVATE_SIDECAR_ROLE,
    }
)

#: Sidecar roles whose missing remotes are advisory (a warning, no action)
#: rather than planner drift. The planner and the non-interactive runner
#: must use the same predicate so they cannot disagree.
_ADVISORY_MISSING_SIDECAR_ROLES = frozenset({ATTACHMENTS_PRIVATE_SIDECAR_ROLE})


def _sidecar_missing_is_drift(role: str) -> bool:
    """Return whether a missing sidecar remote is planner drift.

    ``attachments-private`` is advisory. Every other configured sidecar,
    including agents and public attachments, needs a terminal to create.
    """
    return role not in _ADVISORY_MISSING_SIDECAR_ROLES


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
            if _sidecar_missing_is_drift(role):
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
    deferred_attachments = _deferred_public_attachments_spec(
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
            if not _confirm_sidecar_creation(args, role, preflight):
                if role in _OPTIONAL_HIDDEN_SIDECAR_ROLES:
                    selected_roles.discard(role)
                    continue
                return 1
            authorizations[role] = True

    publish_changes = not getattr(args, "no_commit", False)
    selected_specs = tuple(spec for spec in specs if spec.role in selected_roles)
    outcome: _SidecarOutcome | None = None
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

    if not _verify_beads_public_for_attachments(
        selected_specs=selected_specs,
        outcome=outcome,
    ):
        return 0
    if not _prompt_public_attachments_creation(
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


def _confirm_sidecar_creation(
    args: argparse.Namespace,
    role: str,
    preflight: SddSidecarPreflight,
) -> bool:
    if role == AGENTS_SIDECAR_ROLE:
        return _confirm_agents_sidecar_creation(args, preflight)
    if role == ATTACHMENTS_SIDECAR_ROLE:
        return _confirm_attachments_sidecar_creation(args, preflight)
    if role == ATTACHMENTS_PRIVATE_SIDECAR_ROLE:
        return _confirm_attachments_private_sidecar_creation(args, preflight)

    stdin: TextIO = getattr(args, "_init_stdin", None) or sys.stdin
    resource = f"{preflight.provider} sidecar repository"
    if not stdin.isatty():
        print(
            f"error: {resource} creation cancelled: interactive y/yes confirmation is required",
            file=sys.stderr,
        )
        return False

    input_func = getattr(args, "_init_input_func", None) or input
    prompt = (
        f"Create {preflight.visibility} {preflight.provider} sidecar repository "
        f"{preflight.repo} on {preflight.host}? [y/N] "
    )
    try:
        answer = input_func(prompt)
    except EOFError:
        print(
            f"error: {resource} creation cancelled: no confirmation was received",
            file=sys.stderr,
        )
        return False
    except KeyboardInterrupt:
        print(f"\nerror: {resource} creation cancelled", file=sys.stderr)
        return False
    if answer.strip().lower() in {"y", "yes"}:
        return True
    print(
        f"{resource} creation cancelled; repository initialization is incomplete",
        file=sys.stderr,
    )
    return False


def _confirm_agents_sidecar_creation(
    args: argparse.Namespace,
    preflight: SddSidecarPreflight,
) -> bool:
    stdin: TextIO = getattr(args, "_init_stdin", None) or sys.stdin
    resource = f"{preflight.provider} agents sidecar repository"
    if not stdin.isatty():
        print(
            f"warning: {resource} creation refused: interactive y/yes "
            "confirmation is required; run `sase repo init` interactively "
            "to create it; continuing without the agents sidecar",
            file=sys.stderr,
        )
        return False

    input_func = getattr(args, "_init_input_func", None) or input
    visibility = preflight.visibility.strip() or "public"
    prompt = (
        "The agents sidecar will PUBLISH SASE agent data for this project "
        "across machines. One publication includes the committing agent's "
        "complete project-scoped top-level hood: active prompts, waiting, "
        "failed, terminal, and dismissed runs, allowlisted metadata, commit "
        "associations, and readable chat transcripts. Later syncs can refresh "
        "the same runs with newly available transcripts.\n"
        f"Repository visibility: {visibility.upper()}.\n"
        "Set repos.sidecar.builtin.agents.visibility: private in sase/sase.yml "
        "for a private repository, or disabled: true to opt out.\n\n"
        f"Create {visibility} {preflight.provider} agents sidecar repository "
        f"{preflight.repo} on {preflight.host}? [y/N] "
    )
    try:
        answer = input_func(prompt)
    except EOFError:
        print(
            f"warning: {resource} creation refused: no confirmation was "
            "received; rerun `sase repo init` interactively to create it; "
            "continuing without the agents sidecar",
            file=sys.stderr,
        )
        return False
    except KeyboardInterrupt:
        print(
            f"\nwarning: {resource} creation refused; rerun `sase repo init` "
            "interactively to create it; continuing without the agents sidecar",
            file=sys.stderr,
        )
        return False
    if answer.strip().lower() in {"y", "yes"}:
        return True
    print(
        f"warning: {resource} creation declined; continuing without the agents sidecar",
        file=sys.stderr,
    )
    return False


def _deferred_public_attachments_spec(
    spec: SidecarInitSpec | None,
    preflight: SddSidecarPreflight | None,
    *,
    selected_roles: set[str],
    is_tty: bool,
) -> SidecarInitSpec | None:
    """Return the missing public attachments spec for post-init verification."""

    if (
        not is_tty
        or spec is None
        or preflight is None
        or ATTACHMENTS_SIDECAR_ROLE not in selected_roles
        or preflight.status != "not_found"
        or spec.visibility.strip().casefold() != "public"
        or preflight.visibility.strip().casefold() != "public"
    ):
        return None
    return spec


def _initialized_beads_remote_url(outcome: _SidecarOutcome) -> str | None:
    """Return the actual remote URL for the initialized beads sidecar."""

    record = outcome.record
    if record is not None:
        beads = record.beads
        if beads is not None and beads.remote_url.strip():
            return beads.remote_url.strip()
        return None
    beads_root = outcome.roots.get(BEADS_SIDECAR_ROLE)
    if beads_root is None:
        return None
    from sase.sdd._store_git import git_remote_url

    origin = git_remote_url(Path(beads_root))
    return origin.strip() if origin and origin.strip() else None


def _verify_beads_public_for_attachments(
    *,
    selected_specs: tuple[SidecarInitSpec, ...],
    outcome: _SidecarOutcome | None,
) -> bool:
    """Verify that this project's initialized beads sidecar is publicly readable."""

    beads_spec = next(
        (spec for spec in selected_specs if spec.role == BEADS_SIDECAR_ROLE),
        None,
    )
    if beads_spec is None or outcome is None:
        print(
            "warning: attachments sidecar creation skipped: the beads sidecar is "
            "not enabled for this project; enable it and rerun `sase repo init` "
            "(or set repos.sidecar.builtin.attachments.disabled: true to opt "
            "out); continuing without the attachments sidecar",
            file=sys.stderr,
        )
        return False
    if beads_spec.visibility.strip().casefold() != "public":
        print(
            "warning: attachments sidecar creation skipped: the beads sidecar is "
            "configured as private (repos.sidecar.builtin.beads.visibility: "
            "private); continuing without the attachments sidecar",
            file=sys.stderr,
        )
        return False

    beads_remote = _initialized_beads_remote_url(outcome)
    if not beads_remote:
        print(
            "warning: attachments sidecar creation skipped: could not determine "
            "the beads sidecar remote URL to verify anonymous access; rerun "
            "`sase repo init` once the remote is configured; continuing without "
            "the attachments sidecar",
            file=sys.stderr,
        )
        return False

    try:
        from sase.bead.attachments.remote_visibility import resolve_remote_visibility

        visibility = resolve_remote_visibility(beads_remote, refresh=True)
    except PublicationDrainTimedOut:
        raise
    except Exception:
        visibility = "unknown"

    if visibility == "public":
        return True
    if visibility == "private":
        print(
            f"warning: attachments sidecar creation skipped: the beads remote "
            f"{beads_remote} denied anonymous access; verify that the "
            "repository is public and rerun `sase repo init` (or set "
            "repos.sidecar.builtin.attachments.disabled: true to opt out); "
            "continuing without the attachments sidecar",
            file=sys.stderr,
        )
        return False
    print(
        f"warning: attachments sidecar creation skipped: could not verify "
        f"anonymous access to the beads remote {beads_remote} (probe was "
        "unavailable or inconclusive); rerun `sase repo init` to retry "
        "verification; continuing without the attachments sidecar",
        file=sys.stderr,
    )
    return False


def _prompt_public_attachments_creation(
    args: argparse.Namespace,
    preflight: SddSidecarPreflight,
) -> bool:
    """Ask the user for consent to create the public attachments sidecar."""

    resource = f"{preflight.provider} attachments sidecar repository"
    input_func = getattr(args, "_init_input_func", None) or input
    prompt = (
        "The attachments sidecar will hold public bead attachment bytes for "
        "this project. Anyone who can read the beads sidecar can read it.\n"
        "Repository visibility: PUBLIC.\n"
        "Set repos.sidecar.builtin.attachments.disabled: true in sase/sase.yml "
        "to opt out.\n\n"
        f"Create public {preflight.provider} attachments sidecar repository "
        f"{preflight.repo} on {preflight.host}? [Y/n] "
    )
    try:
        answer = input_func(prompt)
    except EOFError:
        print(
            f"warning: {resource} creation refused: no confirmation was "
            "received; rerun `sase repo init` interactively to create it; "
            "continuing without the attachments sidecar",
            file=sys.stderr,
        )
        return False
    except KeyboardInterrupt:
        print(
            f"\nwarning: {resource} creation refused; rerun `sase repo init` "
            "interactively to create it; continuing without the attachments "
            "sidecar",
            file=sys.stderr,
        )
        return False
    if answer.strip() == "" or answer.strip().lower() in {"y", "yes"}:
        return True
    print(
        "warning: attachments sidecar creation declined; continuing without "
        "the attachments sidecar",
        file=sys.stderr,
    )
    return False


def _confirm_attachments_sidecar_creation(
    args: argparse.Namespace,
    preflight: SddSidecarPreflight,
) -> bool:
    stdin: TextIO = getattr(args, "_init_stdin", None) or sys.stdin
    resource = f"{preflight.provider} attachments sidecar repository"
    if not stdin.isatty():
        print(
            f"warning: {resource} creation refused: interactive confirmation "
            "is required; run `sase repo init` interactively to create it; "
            "continuing without the attachments sidecar",
            file=sys.stderr,
        )
        return False
    print(
        "warning: attachments sidecar creation skipped: public visibility is "
        "required; continuing without the attachments sidecar",
        file=sys.stderr,
    )
    return False


def _confirm_attachments_private_sidecar_creation(
    args: argparse.Namespace,
    preflight: SddSidecarPreflight,
) -> bool:
    stdin: TextIO = getattr(args, "_init_stdin", None) or sys.stdin
    resource = f"{preflight.provider} attachments-private sidecar repository"
    if not stdin.isatty():
        print(
            f"warning: {resource} creation refused: interactive y/yes "
            "confirmation is required; run `sase repo init` interactively "
            "to create it; continuing without the attachments-private sidecar",
            file=sys.stderr,
        )
        return False

    input_func = getattr(args, "_init_input_func", None) or input
    visibility = preflight.visibility.strip() or "private"
    prompt = (
        "The attachments-private sidecar will hold private bead attachment "
        "bytes for this project.\n"
        f"Repository visibility: {visibility.upper()}.\n"
        "Set repos.sidecar.builtin.attachments-private.disabled: true in "
        "sase/sase.yml to opt out.\n\n"
        f"Create {visibility} {preflight.provider} attachments-private "
        f"sidecar repository {preflight.repo} on {preflight.host}? [y/N] "
    )
    try:
        answer = input_func(prompt)
    except EOFError:
        print(
            f"warning: {resource} creation refused: no confirmation was "
            "received; rerun `sase repo init` interactively to create it; "
            "continuing without the attachments-private sidecar",
            file=sys.stderr,
        )
        return False
    except KeyboardInterrupt:
        print(
            f"\nwarning: {resource} creation refused; rerun `sase repo init` "
            "interactively to create it; continuing without the "
            "attachments-private sidecar",
            file=sys.stderr,
        )
        return False
    if answer.strip().lower() in {"y", "yes"}:
        return True
    print(
        f"warning: {resource} creation declined; continuing without the "
        "attachments-private sidecar",
        file=sys.stderr,
    )
    return False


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
        if needs_connection and not _sidecar_missing_is_drift(spec.role):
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


__all__ = [
    "plan_legacy_store_actions",
    "plan_sidecar_actions",
    "run_configured_sidecars",
    "run_legacy_store_init",
    "run_materialized_sidecars",
]
