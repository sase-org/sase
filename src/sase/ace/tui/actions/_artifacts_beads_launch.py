"""Work-launch actions for the Artifacts Beads pane."""

from __future__ import annotations

from pathlib import Path

from sase.bead.model import IssueType, Status
from sase.bead.standing import scheduler_managed

from ..widgets.artifacts.beads_list import BeadRow
from ..widgets.artifacts.beads_pane import ArtifactsBeadsPane
from ._artifacts_beads_common import ArtifactsBeadsCommonMixin


class ArtifactsBeadsLaunchActionsMixin(ArtifactsBeadsCommonMixin):
    """Launch task and epic work from the selected bead."""

    def action_beads_launch_work(self) -> None:
        selected = self._selected_bead()
        if selected is None:
            return
        pane, row = selected
        issue = row.issue
        if scheduler_managed(issue):
            self._refuse_scheduler_managed(row, "cannot be launched here")
            return
        from ..widgets.artifacts.beads_stranded import cached_bead_verdict

        verdict = cached_bead_verdict(row.project, issue.id)
        if verdict is not None and verdict.state in {"stranded", "blocked"}:
            from ._stranded_resolve_actions import open_stranded_resolve_modal

            open_stranded_resolve_modal(self, row.project, issue.id)
            return
        if issue.issue_type is IssueType.PHASE:
            self.notify(  # type: ignore[attr-defined]
                "Phases launch with their epic", severity="warning"
            )
            return
        if issue.status is Status.CLOSED:
            self.notify(  # type: ignore[attr-defined]
                "Closed beads cannot be launched", severity="warning"
            )
            return
        if issue.issue_type is IssueType.TASK:
            if issue.status not in {Status.OPEN, Status.READY}:
                self.notify(  # type: ignore[attr-defined]
                    "Only open or ready task beads can be launched",
                    severity="warning",
                )
                return
            self._submit_task_bead_launch(pane, row)
            return
        snapshot = pane.snapshot
        key = (row.project, issue.id)
        if snapshot is None or not snapshot.phases_by_epic.get(key):
            self.notify(  # type: ignore[attr-defined]
                "This epic has no phase beads to launch", severity="warning"
            )
            return
        if key in snapshot.blocked_ids:
            self._notify_beads(
                "This epic is blocked by an unresolved dependency",
                severity="warning",
            )
            return
        from ..modals.confirm_action_modal import ConfirmActionModal

        self.push_screen(  # type: ignore[attr-defined]
            ConfirmActionModal(
                "Launch epic work",
                "Launch all ready phase agents through the bead-work workflow?",
                subject=f"{issue.id} · {issue.title}",
                confirm_label="Launch",
            ),
            lambda confirmed: (
                self._submit_epic_bead_launch(pane, row) if confirmed else None
            ),
        )

    def _submit_task_bead_launch(self, pane: ArtifactsBeadsPane, row: BeadRow) -> None:
        snapshot = pane.snapshot
        workspace = (
            None if snapshot is None else snapshot.workspace_dirs.get(row.project)
        )
        if not workspace:
            self.notify(  # type: ignore[attr-defined]
                "The project workspace is unavailable", severity="warning"
            )
            return
        from .proc_actions import TrackedProcResult

        def task() -> TrackedProcResult[str]:
            from sase.bead.task_gate import cancel_task_triage
            from sase.bead.task_launch import (
                TaskLaunchBlocked,
                submit_task_launch_for_project,
            )

            try:
                launched = submit_task_launch_for_project(
                    row.project, row.issue.id, origin="ace"
                )
            except TaskLaunchBlocked as exc:
                return TrackedProcResult(False, str(exc), error=str(exc))
            cancel_task_triage(
                row.project,
                row.issue.id,
                reason="launched_from_ace",
            )
            return TrackedProcResult(
                True,
                f"Submitted work for {row.issue.id}",
                str(launched.proc_id),
            )

        self._submit_beads_task(
            pane,
            project=row.project,
            bead_id=row.issue.id,
            operation="launch",
            display_name=f"Launch task · {row.issue.id}",
            workspace=workspace,
            task=task,
            refresh_notifications=True,
        )

    def _submit_epic_bead_launch(self, pane: ArtifactsBeadsPane, row: BeadRow) -> None:
        snapshot = pane.snapshot
        workspace = (
            None if snapshot is None else snapshot.workspace_dirs.get(row.project)
        )
        beads_dir = None if snapshot is None else snapshot.beads_dirs.get(row.project)
        if not workspace or not beads_dir:
            self.notify(  # type: ignore[attr-defined]
                "The project bead store is unavailable", severity="warning"
            )
            return
        from .proc_actions import TrackedProcResult

        def task() -> TrackedProcResult[bool]:
            from .artifacts_beads import _launch_scoped_epic

            launched = _launch_scoped_epic(Path(beads_dir), row.issue.id)
            return TrackedProcResult(
                True,
                (
                    f"Launched phase agents for {row.issue.id}"
                    if launched
                    else f"No phase agents needed launching for {row.issue.id}"
                ),
                launched,
            )

        self._submit_beads_task(
            pane,
            project=row.project,
            bead_id=row.issue.id,
            operation="launch",
            display_name=f"Launch epic · {row.issue.id}",
            workspace=workspace,
            task=task,
        )
