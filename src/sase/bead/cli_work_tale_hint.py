"""Point from a task launch to the task's approved tale, if it has one."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.bead.model import Issue
    from sase.bead.project import BeadProject


def print_approved_tale_hint(
    store: BeadProject, issue: Issue, *, project: str | None
) -> None:
    """Say how to implement the newest approved tale of *issue*, and never fail.

    *project* owns the task. Without it the task is in the current checkout's store.
    """
    try:
        ref = _approved_tale(store, issue, project)
    except Exception:  # noqa: BLE001 - a hint must never stop a launch.
        return
    if ref is not None:
        print(
            "This task has an approved plan. To implement it instead: "
            f"sase bead work {ref}"
        )


def _approved_tale(store: BeadProject, issue: Issue, project: str | None) -> str | None:
    from sase.bead.cli_detail_approved_plans import approved_plans_for_detail
    from sase.bead.cli_detail_context import plan_reference_roots
    from sase.bead.cli_detail_resolution import resolve_issue_detail
    from sase.bead.store_locator import canonical_plans_dir_for_project

    if project is None:
        roots = plan_reference_roots()
    else:
        archive = canonical_plans_dir_for_project(project)
        roots = () if archive is None else (archive,)
    plans = approved_plans_for_detail(resolve_issue_detail(store, issue), roots)
    return next((plan.ref for plan in plans if plan.tier == "tale"), None)


__all__ = ["print_approved_tale_hint"]
