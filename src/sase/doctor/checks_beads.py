"""Bead store checks for ``sase doctor``."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from sase.diagnostics import CheckSpec, CheckStatus, DiagnosticCheck
from sase.doctor._bead_store import (
    MAX_DETAIL_ROWS,
    find_existing_beads_dir,
    project_beads_check_spec,
)

if TYPE_CHECKING:
    from sase.doctor.runner import DoctorContext


def bead_check_specs(context: DoctorContext) -> tuple[CheckSpec, ...]:
    """Return default bead check specs."""
    return (
        project_beads_check_spec(context),
        CheckSpec(
            id="project.bead_pages",
            group="project",
            title="Published bead pages",
            runner=lambda: _check_bead_page_commit_links(context),
        ),
        CheckSpec(
            id="beads.task_types",
            group="beads",
            title="Task-type catalog",
            runner=_check_task_types,
        ),
        CheckSpec(
            id="beads.touch_index",
            group="beads",
            title="Agent/bead touch index",
            runner=lambda: _check_touch_index(context),
        ),
    )


def _check_bead_page_commit_links(context: DoctorContext) -> DiagnosticCheck:
    """Report published commit links that name the wrong repository.

    A bare short SHA on a published page claims the primary repository, so a
    bare label pointing at a sidecar or linked remote means the projection that
    wrote the page walked the wrong repository. The symptom is cheap to detect
    from the published bytes and silently degraded 21 lineages before anything
    surfaced it.
    """
    from sase.bead_pages.audit import audit_commit_link_attribution

    pages_root, remote_url = _bead_pages_audit_inputs(context)
    if pages_root is None or not pages_root.is_dir() or not remote_url:
        return DiagnosticCheck(
            id="project.bead_pages",
            group="project",
            status="SKIP",
            title="Published bead pages",
            summary="no published bead pages with a resolvable primary remote",
            data={
                "pages_root": str(pages_root) if pages_root is not None else None,
                "primary_remote_url": remote_url,
            },
        )

    findings = audit_commit_link_attribution(
        pages_root,
        primary_remote_url=remote_url,
    )
    details = tuple(
        f"{finding.page}: `{finding.label}` links to {finding.url}"
        for finding in findings[:MAX_DETAIL_ROWS]
    )
    return DiagnosticCheck(
        id="project.bead_pages",
        group="project",
        status="ERROR" if findings else "OK",
        title="Published bead pages",
        summary=(
            f"{len(findings)} published commit link(s) misattributed to the "
            "primary repository"
            if findings
            else "published commit links name their own repository"
        ),
        details=details,
        next_steps=(("Run `sase bead pages refresh --write`.",) if findings else ()),
        data={
            "pages_root": str(pages_root),
            "primary_remote_url": remote_url,
            "misattributed": [
                {
                    "page": str(finding.page),
                    "label": finding.label,
                    "url": finding.url,
                }
                for finding in findings
            ],
        },
    )


def _bead_pages_audit_inputs(
    context: DoctorContext,
) -> tuple[Path | None, str | None]:
    """Resolve the published pages root and the primary repository remote."""
    try:
        from sase.bead_pages.paths import BEAD_PAGES_DIRNAME
        from sase.sdd.checkout_anchor import resolve_checkout_anchor
        from sase.sdd.hosted_links import resolve_origin_remote_url
        from sase.sdd.plan_refs import workspace_context_for_plan_resolution
        from sase.sdd.store import resolve_sdd_store

        anchor = resolve_checkout_anchor(context.cwd)
        primary_root, workspace_num = workspace_context_for_plan_resolution(
            anchor.primary_root
        )
        store = resolve_sdd_store(primary_root, workspace_num)
        if not store.is_sidecar_storage or store.beads_dir is None:
            return None, None
        pages_root = store.repo_root_for_kind("beads") / BEAD_PAGES_DIRNAME
        return pages_root, resolve_origin_remote_url(primary_root)
    except Exception:  # noqa: BLE001 - a doctor check never breaks the report.
        return None, None


def _check_touch_index(context: DoctorContext) -> DiagnosticCheck:
    """Report agent/bead touch-index staleness and schema mismatch.

    The index is a derived cache: a missing file is a cold cache that the
    next bead mutation, sync, or housekeeping tick rebuilds, while a stale
    or wrong-schema file means the metadata panel is reading old answers.
    The status probe is stat-only, so this check never pays for a reduction.
    """
    from sase.core.bead_touch_index_facade import (
        BeadTouchIndexStatus,
        resolve_touch_index_project,
        touch_index_path,
        touch_index_status,
    )

    beads_dir = find_existing_beads_dir(context)
    if beads_dir is None:
        return DiagnosticCheck(
            id="beads.touch_index",
            group="beads",
            status="SKIP",
            title="Agent/bead touch index",
            summary="no bead store found for this checkout or project",
            data={"project": context.project},
        )
    project = resolve_touch_index_project(project=context.project, cwd=context.cwd)
    if not project:
        return DiagnosticCheck(
            id="beads.touch_index",
            group="beads",
            status="SKIP",
            title="Agent/bead touch index",
            summary="no SASE project found for this checkout",
            data={"beads_dir": str(beads_dir)},
        )
    index_path = touch_index_path(project)
    try:
        status: BeadTouchIndexStatus = touch_index_status(beads_dir, index_path)
    except Exception as exc:  # noqa: BLE001 - a doctor check never breaks the report.
        return DiagnosticCheck(
            id="beads.touch_index",
            group="beads",
            status="ERROR",
            title="Agent/bead touch index",
            summary=f"touch-index status probe failed: {exc}",
            data={"beads_dir": str(beads_dir), "index": str(index_path)},
        )
    data = {
        "beads_dir": str(beads_dir),
        "index": str(index_path),
        "state": status.state,
        "generation": status.generation,
        "indexed_streams": status.indexed_streams,
        "current_streams": status.current_streams,
        "changed_streams": list(status.changed_streams[:MAX_DETAIL_ROWS]),
        "vanished_streams": list(status.vanished_streams[:MAX_DETAIL_ROWS]),
    }
    if status.state == "fresh":
        return DiagnosticCheck(
            id="beads.touch_index",
            group="beads",
            status="OK",
            title="Agent/bead touch index",
            summary=(f"touch index fresh: {status.indexed_streams} stream(s) indexed"),
            data=data,
        )
    if status.state == "missing":
        return DiagnosticCheck(
            id="beads.touch_index",
            group="beads",
            status="OK",
            title="Agent/bead touch index",
            summary=(
                "touch index not built yet; the next bead mutation, sync, "
                "or housekeeping tick builds it"
            ),
            data=data,
        )
    if status.state == "stale":
        changed = len(status.changed_streams)
        vanished = len(status.vanished_streams)
        return DiagnosticCheck(
            id="beads.touch_index",
            group="beads",
            status="WARN",
            title="Agent/bead touch index",
            summary=(
                f"touch index stale: {changed} changed, {vanished} vanished "
                f"stream(s) since {status.generation or 'the last refresh'}"
            ),
            details=tuple(f"changed: {name}" for name in status.changed_streams[:5])
            + tuple(f"vanished: {name}" for name in status.vanished_streams[:5]),
            next_steps=(
                "Run any `sase bead` mutation or wait for the next "
                "housekeeping tick to refresh the index.",
            ),
            data=data,
        )
    return DiagnosticCheck(
        id="beads.touch_index",
        group="beads",
        status="WARN",
        title="Agent/bead touch index",
        summary=(
            f"touch index {status.state}; the next refresh rebuilds it "
            "from the event streams"
        ),
        next_steps=(
            "Run any `sase bead` mutation or wait for the next "
            "housekeeping tick to rebuild the index.",
        ),
        data=data,
    )


def _check_task_types() -> DiagnosticCheck:
    """Surface task-type catalog assembly diagnostics."""
    from sase.task_types import get_task_type_registry

    registry = get_task_type_registry()
    errors = [d for d in registry.diagnostics if d.severity == "error"]
    warnings = [d for d in registry.diagnostics if d.severity == "warning"]
    status: CheckStatus = "ERROR" if errors else ("WARN" if warnings else "OK")
    details = tuple(
        f"[{d.severity}] {d.code}: {d.message}"
        for d in (*errors, *warnings)[:MAX_DETAIL_ROWS]
    )
    return DiagnosticCheck(
        id="beads.task_types",
        group="beads",
        status=status,
        title="Task-type catalog",
        summary=(
            f"{len(registry.records)} task type(s), {len(errors)} error(s), "
            f"{len(warnings)} warning(s)"
        ),
        details=details,
        next_steps=(
            ("Run `sase bead task-type list -a` to inspect the assembled catalog.",)
            if errors or warnings
            else ()
        ),
        data={
            "task_types": sorted(registry.by_slug),
            "error_count": len(errors),
            "warning_count": len(warnings),
        },
    )


__all__ = [
    "bead_check_specs",
]
