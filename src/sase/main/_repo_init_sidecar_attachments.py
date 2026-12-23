"""Public attachments sidecar gating for ``sase repo init``.

The public attachments sidecar is created only after the beads sidecar has been
initialized and verified as anonymously readable.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
import sys
from typing import TYPE_CHECKING, Protocol

from sase._interruptions import PublicationDrainTimedOut
from sase._linked_repo_config import ATTACHMENTS_SIDECAR_ROLE, BEADS_SIDECAR_ROLE

if TYPE_CHECKING:
    from sase.sdd._sidecar_init import SidecarInitSpec
    from sase.sdd._store_types import SddStoreRecord
    from sase.workspace_provider import SddSidecarPreflight


class SidecarOutcome(Protocol):
    @property
    def record(self) -> SddStoreRecord | None: ...

    @property
    def roots(self) -> Mapping[str, Path]: ...


def deferred_public_attachments_spec(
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


def verify_beads_public_for_attachments(
    *,
    selected_specs: tuple[SidecarInitSpec, ...],
    outcome: SidecarOutcome | None,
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


def _initialized_beads_remote_url(outcome: SidecarOutcome) -> str | None:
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
