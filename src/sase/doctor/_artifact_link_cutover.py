"""Cutover marker validation for artifact-link event stores."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sase.diagnostics import DiagnosticCheck
from sase.doctor._artifact_links_common import project_key as resolve_project_key
from sase.doctor._artifact_links_common import resolve_store
from sase.sdd._artifact_link_cutover_state import (
    ArtifactLinkCutoverMarker,
    inspect_artifact_link_cutover_markers,
)
from sase.sdd.artifact_link_import_indexes import (
    artifact_link_legacy_links_tree_identity,
)
from sase.sdd.artifact_link_store import ArtifactLinkStore

if TYPE_CHECKING:
    from sase.doctor.runner import DoctorContext

_CUTOVER_CHECK_ID = "project.artifact_link_cutover"
_CUTOVER_TITLE = "Artifact link cutover marker"


def check_artifact_link_cutover(context: DoctorContext) -> DiagnosticCheck:
    """Validate artifact-link event-store cutover markers."""

    store = resolve_store(context)
    if store is None:
        return DiagnosticCheck(
            id=_CUTOVER_CHECK_ID,
            group="project",
            status="SKIP",
            title=_CUTOVER_TITLE,
            summary="no SDD store found in this checkout",
            data={"state": "unknown"},
        )
    try:
        project_key = resolve_project_key(context)
    except Exception as exc:  # noqa: BLE001 - doctor should report config failures.
        return DiagnosticCheck(
            id=_CUTOVER_CHECK_ID,
            group="project",
            status="ERROR",
            title=_CUTOVER_TITLE,
            summary="could not resolve a canonical project key for artifact links",
            next_steps=str(exc),
            data={"state": "unknown", "error": str(exc)},
        )
    if not project_key:
        return DiagnosticCheck(
            id=_CUTOVER_CHECK_ID,
            group="project",
            status="ERROR",
            title=_CUTOVER_TITLE,
            summary="could not resolve a canonical project key for artifact links",
            data={"state": "unknown"},
        )

    adapter = ArtifactLinkStore.from_sdd_store(store, project_key)
    try:
        inspection = inspect_artifact_link_cutover_markers(
            adapter.sidecar_roots,
            project_key=project_key,
        )
    except Exception as exc:  # noqa: BLE001 - malformed markers fail closed.
        return DiagnosticCheck(
            id=_CUTOVER_CHECK_ID,
            group="project",
            status="ERROR",
            title=_CUTOVER_TITLE,
            summary="artifact-link cutover marker is invalid",
            next_steps=(
                "Repair link-events/STORE.json in every document sidecar root "
                "before reading or writing artifact links.",
            ),
            data={"state": "invalid", "error": str(exc)},
        )
    if inspection.marker is None:
        summary = "no artifact-link cutover marker present"
        if inspection.unobserved_roles:
            summary += (
                " (not cloned here: " + ", ".join(inspection.unobserved_roles) + ")"
            )
        return DiagnosticCheck(
            id=_CUTOVER_CHECK_ID,
            group="project",
            status="OK",
            title=_CUTOVER_TITLE,
            summary=summary,
            data={
                "state": "none",
                "unobserved_roles": list(inspection.unobserved_roles),
            },
        )
    if inspection.state == "incomplete":
        return DiagnosticCheck(
            id=_CUTOVER_CHECK_ID,
            group="project",
            status="ERROR",
            title=_CUTOVER_TITLE,
            summary="artifact-link cutover is incomplete",
            next_steps=(
                "Resume the import with `sase artifact link import-indexes --apply "
                "<attestation>` before reading or writing artifact links.",
            ),
            data={
                "state": "incomplete",
                "import_id": inspection.marker.import_id,
                "roles": list(inspection.incomplete_roles),
                "diagnostics": list(inspection.diagnostics),
                "unobserved_roles": list(inspection.unobserved_roles),
            },
        )

    stragglers = _cutover_links_tree_stragglers(adapter, inspection.marker)
    if stragglers:
        return DiagnosticCheck(
            id=_CUTOVER_CHECK_ID,
            group="project",
            status="ERROR",
            title=_CUTOVER_TITLE,
            summary="legacy links/ tree changed after artifact-link import",
            next_steps=(
                "Do not commit legacy links/ changes after import. Recreate "
                "the equivalent immutable link events, then restore the links/ "
                "tree to the frozen marker identity. Older SASE binaries do "
                "not understand link-events/STORE.json.",
            ),
            data={
                "state": inspection.state,
                "import_id": inspection.marker.import_id,
                "stragglers": stragglers,
                "unobserved_roles": list(inspection.unobserved_roles),
            },
        )

    summary = f"artifact-link event store is {inspection.state}"
    if inspection.unobserved_roles:
        summary += " (not cloned here: " + ", ".join(inspection.unobserved_roles) + ")"
    return DiagnosticCheck(
        id=_CUTOVER_CHECK_ID,
        group="project",
        status="OK",
        title=_CUTOVER_TITLE,
        summary=summary,
        next_steps=(
            ("Older SASE binaries do not understand link-events/STORE.json.",)
            if inspection.state == "fenced"
            else ()
        ),
        data={
            "state": inspection.state,
            "import_id": inspection.marker.import_id,
            "roles": [role.role for role in inspection.marker.roles],
            "unobserved_roles": list(inspection.unobserved_roles),
        },
    )


def _cutover_links_tree_stragglers(
    adapter: ArtifactLinkStore,
    marker: ArtifactLinkCutoverMarker,
) -> list[dict[str, str]]:
    if marker.state != "imported":
        return []
    stragglers: list[dict[str, str]] = []
    for role in marker.roles:
        root = adapter.sidecar_roots.get(role.kind)
        if root is None:
            continue
        try:
            if not root.expanduser().resolve(strict=False).is_dir():
                continue
        except OSError:
            continue
        current = artifact_link_legacy_links_tree_identity(root)
        if current != role.links_tree:
            stragglers.append(
                {
                    "current_links_tree": current,
                    "frozen_links_tree": role.links_tree,
                    "role": role.role,
                }
            )
    return stragglers
