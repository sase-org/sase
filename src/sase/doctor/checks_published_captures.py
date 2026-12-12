"""Deep check for captures an agents sidecar published before the privacy gate."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING

from sase.agents_sync.prompt_archive.capture_audit import (
    CaptureAudit,
    CaptureAuditError,
    audit_published_captures,
)
from sase.agents_sync.targets import resolve_sync_targets
from sase.diagnostics import CheckSpec, CheckStatus, DiagnosticCheck
from sase.repo_inventory import collect_repo_inventory

if TYPE_CHECKING:
    from sase.doctor.runner import DoctorContext

_CHECK_ID = "project.published_captures"
_TITLE = "Published prompt captures"


def published_captures_check_specs(context: DoctorContext) -> tuple[CheckSpec, ...]:
    """Return the deep check that audits already-published captures."""

    return (
        CheckSpec(
            id=_CHECK_ID,
            group="project",
            title=_TITLE,
            runner=lambda: _check_published_captures(context),
            deep=True,
        ),
    )


def _check_published_captures(context: DoctorContext) -> DiagnosticCheck:
    """Count published objects whose bytes are not known to be public.

    Output names projects, counts, and the private report only. Digests, object
    paths, and source paths stay inside the report.
    """

    projects_root = context.sase_home / "projects"
    targets = resolve_sync_targets(projects_root=projects_root).targets
    if not targets:
        return _result("SKIP", "no enabled project has an agents sidecar")
    inventory = collect_repo_inventory(projects_root).records
    audits: list[CaptureAudit] = []
    failures: list[tuple[str, str]] = []
    for target in targets:
        repositories = [
            record for record in inventory if record.project_key == target.project_key
        ]
        try:
            audit = audit_published_captures(target, repositories)
        except CaptureAuditError as exc:
            failures.append((target.project, str(exc)))
        except Exception as exc:  # noqa: BLE001 - one project never hides another.
            failures.append((target.project, type(exc).__name__))
        else:
            if audit is not None:
                audits.append(audit)

    flagged = [audit for audit in audits if audit.unproven]
    details = [
        f"{audit.project}: {audit.unproven} object(s); private report: "
        f"{audit.report_path}"
        for audit in flagged
    ]
    details.extend(
        f"{audit.project}: could not scan {', '.join(audit.unscanned_repos)}"
        for audit in flagged
        if audit.unscanned_repos
    )
    details.extend(f"{project}: not audited: {why}" for project, why in failures)
    data = {
        "projects": tuple(
            {
                "project": audit.project,
                "unproven_objects": audit.unproven,
                "report_path": str(audit.report_path),
                "unscanned_repositories": audit.unscanned_repos,
            }
            for audit in audits
        ),
        "not_audited": tuple(
            {"project": project, "reason": why} for project, why in failures
        ),
    }
    if flagged:
        total = sum(audit.unproven for audit in flagged)
        details.append(
            "Each count is an upper bound: a public repository this machine does "
            "not know cannot vouch for its files."
        )
        return _result(
            "WARN",
            f"up to {total} published prompt capture(s) are not known to be public "
            "elsewhere",
            details=tuple(details),
            next_steps=(
                "Review the private report(s). Nothing was deleted: removing a "
                "published file also needs a sidecar history rewrite.",
            ),
            data=data,
        )
    if failures:
        return _result(
            "OK" if audits else "SKIP",
            f"no unproven capture found; {len(failures)} agents sidecar(s) could not "
            "be audited",
            details=tuple(details),
            data=data,
        )
    return _result(
        "OK",
        (
            f"{len(audits)} agents sidecar(s) publish no unproven capture"
            if audits
            else "every agents sidecar is verified private"
        ),
        data=data,
    )


def _result(
    status: CheckStatus,
    summary: str,
    *,
    details: tuple[str, ...] = (),
    next_steps: tuple[str, ...] = (),
    data: Mapping[str, object] | None = None,
) -> DiagnosticCheck:
    return DiagnosticCheck(
        id=_CHECK_ID,
        group="project",
        status=status,
        title=_TITLE,
        summary=summary,
        details=details,
        next_steps=next_steps,
        data=data or {},
    )


__all__ = ["published_captures_check_specs"]
