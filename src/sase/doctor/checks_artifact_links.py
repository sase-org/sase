"""Public import facade for artifact-link doctor checks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sase.diagnostics import CheckSpec
from sase.doctor._artifact_link_cutover import check_artifact_link_cutover
from sase.doctor._artifact_links_aggregate import check_artifact_links_aggregate
from sase.doctor._primary_sidecar_link_dirt import (
    PrimarySidecarLinkDirt,
    PrimarySidecarLinkDirtRepairResult,
    apply_primary_sidecar_link_dirt_repairs,
    check_primary_sidecar_link_dirt,
    plan_primary_sidecar_link_dirt_repairs,
)

if TYPE_CHECKING:
    from sase.doctor.runner import DoctorContext


def artifact_links_check_specs(context: DoctorContext) -> tuple[CheckSpec, ...]:
    """Return artifact-link aggregate and primary-sidecar dirt check specs."""

    return (
        CheckSpec(
            id="project.artifact_links_aggregate",
            group="project",
            title="Artifact link aggregate",
            runner=lambda: check_artifact_links_aggregate(context),
        ),
        CheckSpec(
            id="project.primary_sidecar_link_dirt",
            group="project",
            title="Primary sidecar link dirt",
            runner=lambda: check_primary_sidecar_link_dirt(context),
        ),
        CheckSpec(
            id="project.artifact_link_cutover",
            group="project",
            title="Artifact link cutover marker",
            runner=lambda: check_artifact_link_cutover(context),
        ),
    )


__all__ = [
    "PrimarySidecarLinkDirt",
    "PrimarySidecarLinkDirtRepairResult",
    "apply_primary_sidecar_link_dirt_repairs",
    "artifact_links_check_specs",
    "plan_primary_sidecar_link_dirt_repairs",
]
