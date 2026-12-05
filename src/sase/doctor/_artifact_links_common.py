"""Shared resolver helpers for private artifact-link doctor checks."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sase.sdd.artifact_link_store import resolve_artifact_link_project_key

if TYPE_CHECKING:
    from sase.doctor.runner import DoctorContext
    from sase.sdd.store import SddStore


def project_key(context: DoctorContext) -> str | None:
    return resolve_artifact_link_project_key(context.cwd, fallback=context.project)


def resolve_store(context: DoctorContext) -> SddStore | None:
    try:
        from sase.sdd.checkout_anchor import resolve_checkout_anchor
        from sase.sdd.plan_refs import workspace_context_for_plan_resolution
        from sase.sdd.store import resolve_sdd_store

        anchor = resolve_checkout_anchor(context.cwd)
        primary_root, workspace_num = workspace_context_for_plan_resolution(
            anchor.primary_root
        )
        return resolve_sdd_store(primary_root, workspace_num)
    except Exception:  # noqa: BLE001 - a doctor check never breaks the report.
        return None
