"""Aggregate integrity check for durable artifact links."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sase.diagnostics import CheckStatus, DiagnosticCheck
from sase.sdd._artifact_link_store_support import is_projected_row
from sase.sdd.artifact_link_drift import (
    build_artifact_link_index_drift,
    format_artifact_link_index_drift,
)
from sase.sdd._artifact_link_outbox_parked import inspect_artifact_link_parked
from sase.sdd._artifact_link_project_identity import (
    resolve_artifact_link_project_identity,
)
from sase.sdd.artifact_link_store import (
    ArtifactLinkStore,
    artifact_link_aggregate_path,
)
from sase.doctor._artifact_links_common import project_key as resolve_project_key
from sase.doctor._artifact_links_common import resolve_store

if TYPE_CHECKING:
    from sase.doctor.runner import DoctorContext

_CHECK_ID = "project.artifact_links_aggregate"


def check_artifact_links_aggregate(context: DoctorContext) -> DiagnosticCheck:
    """Rebuild-compare the project aggregate against sidecar ``links/`` JSON."""

    store = resolve_store(context)
    if store is None:
        return DiagnosticCheck(
            id=_CHECK_ID,
            group="project",
            status="SKIP",
            title="Artifact link aggregate",
            summary="no SDD store found in this checkout",
            data={"stale": False},
        )

    try:
        project_key = resolve_project_key(context)
    except Exception as exc:  # noqa: BLE001 - make config failures actionable
        return DiagnosticCheck(
            id=_CHECK_ID,
            group="project",
            status="ERROR",
            title="Artifact link aggregate",
            summary="could not resolve a canonical project key for artifact links",
            next_steps=str(exc),
            data={"stale": False, "error": str(exc)},
        )
    if not project_key:
        return DiagnosticCheck(
            id=_CHECK_ID,
            group="project",
            status="ERROR",
            title="Artifact link aggregate",
            summary="could not resolve a canonical project key for artifact links",
            next_steps=(
                "Check the workspace marker, ProjectSpec key, PROJECT_NAME, "
                "aliases, and provider slug for this checkout.",
            ),
            data={"stale": False},
        )

    adapter = ArtifactLinkStore.from_sdd_store(store, project_key)
    on_disk = adapter.load_aggregate()
    expected = adapter.preview_aggregate()
    drift = build_artifact_link_index_drift(
        expected_rows=expected.get("rows", []),
        indexed_rows=on_disk.get("rows", []),
    )
    stale = drift.has_drift
    missing = not artifact_link_aggregate_path(project_key).is_file()
    expected_count = len(expected["rows"])
    projected_count = sum(1 for row in expected["rows"] if is_projected_row(row))
    parked = _parked_check_data(adapter)
    if missing and expected_count == 0:
        return DiagnosticCheck(
            id=_CHECK_ID,
            group="project",
            status="OK",
            title="Artifact link aggregate",
            summary=_aggregate_summary(
                expected_count, _parked_count(parked), empty=True
            ),
            data={"stale": False, "rows": 0, **parked},
        )
    if missing or stale:
        status: CheckStatus = "ERROR"
        return DiagnosticCheck(
            id=_CHECK_ID,
            group="project",
            status=status,
            title="Artifact link aggregate",
            summary=(
                "artifact-links aggregate is missing or stale versus durable links"
            ),
            next_steps=(
                "Rebuild ~/.sase/projects/<key>/artifact-links.json "
                "from durable store rows and projection rules; "
                f"{format_artifact_link_index_drift(drift)}.",
            ),
            data={
                "stale": True,
                "missing": missing,
                "rows": expected_count,
                "projected_rows": projected_count,
                "missing_rows": drift.missing.total,
                "extra_rows": drift.extra.total,
                "missing_by_relation": dict(drift.missing.by_relation),
                "extra_by_relation": dict(drift.extra.by_relation),
                **parked,
            },
        )
    return DiagnosticCheck(
        id=_CHECK_ID,
        group="project",
        status="OK",
        title="Artifact link aggregate",
        summary=_aggregate_summary(expected_count, _parked_count(parked)),
        data={
            "stale": False,
            "rows": expected_count,
            "projected_rows": projected_count,
            **parked,
        },
    )


def _parked_check_data(store: ArtifactLinkStore) -> dict[str, object]:
    try:
        identity = resolve_artifact_link_project_identity(
            store.project_key, store.sidecar_roots
        )
        stats = inspect_artifact_link_parked(
            store.project_key, former_project_keys=identity.local_former_keys
        )
    except Exception:  # noqa: BLE001 - parked counts must not fail the check.
        return {"parked": 0, "parked_by_reason": {}}
    return {
        "parked": stats.parked,
        "parked_by_reason": dict(stats.parked_by_reason),
    }


def _parked_count(data: dict[str, object]) -> int:
    value = data.get("parked", 0)
    return value if isinstance(value, int) else 0


def _aggregate_summary(rows: int, parked: int, *, empty: bool = False) -> str:
    parked_count = parked
    if empty and parked_count == 0:
        return "no artifact link rows to index"
    summary = (
        "no artifact link rows to index"
        if empty
        else f"{rows} artifact link row(s) indexed"
    )
    if parked_count:
        summary += f"; {parked_count} parked outbox operation(s)"
    return summary
