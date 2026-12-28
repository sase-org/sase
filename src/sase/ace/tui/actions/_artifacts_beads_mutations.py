"""Mutation actions for the Artifacts Beads pane."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.bead.model import Issue, IssueType, Status
from sase.bead.standing import scheduler_managed

from ..widgets.artifacts.beads_list import BeadRow
from ..widgets.artifacts.beads_pane import ArtifactsBeadsPane
from ._artifacts_beads_common import (
    ArtifactsBeadsCommonMixin,
    bead_note_author,
    next_bead_status,
    unclosed_descendant_ids,
)

if TYPE_CHECKING:
    from sase.agent.bead_stop.report import BeadAgentsReport

    from ..modals.bead_close_modal import BeadCloseResult
    from ..modals.bead_create_modal import BeadCreateResult
    from ..modals.bead_snooze_modal import BeadSnoozeChoice


# Only a task bead has a snooze, and the store accepts one only from these
# statuses. Checking here keeps the refusal in the modal-less fast path: a
# claimed or in-progress task never opens a picker it cannot act on.
_SNOOZABLE_STATUSES = frozenset({Status.OPEN, Status.READY, Status.SNOOZED})


class ArtifactsBeadsMutationActionsMixin(ArtifactsBeadsCommonMixin):
    def action_beads_cycle_status(self) -> None:
        selected = self._selected_bead()
        if selected is None:
            return
        pane, row = selected
        if scheduler_managed(row.issue):
            self._refuse_scheduler_managed(row, "has no status to cycle")
            return
        target = next_bead_status(row.issue)
        settle_triage = (
            row.issue.issue_type is IssueType.TASK and target is Status.CLOSED
        )

        def mutate(project: Any) -> Issue:
            return project.update(row.issue.id, status=target.value)

        self._submit_bead_mutation(
            pane,
            row,
            operation="status",
            display_name=f"Set status · {row.issue.id}",
            success_message=f"Set {row.issue.id} to {target.value}",
            mutation=mutate,
            commit_operation="update",
            settle_triage_reason="closed_from_ace" if settle_triage else None,
        )

    def action_beads_edit(self) -> None:
        selected = self._selected_bead()
        if selected is None:
            return
        pane, row = selected
        from ..modals.bead_editor_modal import BeadEditorModal, BeadEditorResult

        def dismissed(result: BeadEditorResult | None) -> None:
            if result is None:
                return
            fields = result.changed_fields(row.issue)
            if not fields:
                self.notify("No bead changes to save")  # type: ignore[attr-defined]
                return

            def mutate(project: Any) -> Issue:
                return project.update(row.issue.id, **fields)

            self._submit_bead_mutation(
                pane,
                row,
                operation="edit",
                display_name=f"Edit bead · {row.issue.id}",
                success_message=f"Updated {row.issue.id}",
                mutation=mutate,
                commit_operation="update",
                settle_triage_reason=(
                    "closed_from_ace"
                    if row.issue.issue_type is IssueType.TASK
                    and fields.get("status") == Status.CLOSED.value
                    else None
                ),
            )

        self.push_screen(BeadEditorModal(row.issue), dismissed)  # type: ignore[attr-defined]

    def action_beads_toggle_note_audience(self) -> None:
        """Say where the audience of a note is chosen: in the Add note dialog.

        The dialog binds the configured key itself, because an open dialog
        hides the app's own bindings.
        """
        self._notify_beads("Open a bead note (N) first to toggle attachment audience")

    def action_beads_add_note(self) -> None:
        selected = self._selected_bead()
        if selected is None:
            return
        pane, row = selected
        from .bead_note_flow import open_bead_note

        open_bead_note(
            self,
            row.project,
            row.issue.id,
            after_save=pane.request_explicit_refresh,
        )

    def action_beads_snooze(self) -> None:
        selected = self._selected_bead()
        if selected is None:
            return
        pane, row = selected
        issue = row.issue
        if issue.task_type == "standing":
            self._toggle_standing_pause(pane, row)
            return
        if scheduler_managed(issue):
            self._refuse_scheduler_managed(row, "cannot be snoozed")
            return
        if issue.issue_type is not IssueType.TASK:
            self._notify_beads("Only task beads can be snoozed", severity="warning")
            return
        if issue.status not in _SNOOZABLE_STATUSES:
            self._notify_beads(
                "Only open, ready, and already snoozed task beads can be snoozed",
                severity="warning",
            )
            return
        from ..modals.bead_snooze_modal import BeadSnoozeModal

        def dismissed(choice: BeadSnoozeChoice | None) -> None:
            if choice is not None:
                self._submit_bead_snooze(pane, row, choice)

        self.push_screen(BeadSnoozeModal(issue), dismissed)  # type: ignore[attr-defined]

    def _toggle_standing_pause(self, pane: ArtifactsBeadsPane, row: BeadRow) -> None:
        """Pause a standing task with a reason, or offer to resume a paused one."""
        issue = row.issue
        if issue.status is Status.CLOSED:
            self._notify_beads("Reopen this standing task first", severity="warning")
            return

        def submit(operation: str, done: str, reason: str | None) -> None:
            self._submit_bead_mutation(
                pane,
                row,
                operation=f"standing-{operation}",
                display_name=f"{operation.capitalize()} standing task · {issue.id}",
                success_message=f"{done} {issue.id}",
                mutation=lambda project: project.set_standing_pause(issue.id, reason),
                commit_operation="update",
            )

        if issue.task_type_fields.get("paused_at", "").strip():
            from ..modals.confirm_action_modal import ConfirmActionModal

            why = issue.task_type_fields.get("paused_reason", "").strip()
            self.push_screen(  # type: ignore[attr-defined]
                ConfirmActionModal(
                    "Resume standing task",
                    f"Paused: {why or 'no reason recorded'}\n"
                    "Resuming lets its check start agents again and forgets "
                    "earlier misses.",
                    subject=f"{issue.id} · {issue.title}",
                    confirm_label="Resume",
                ),
                lambda confirmed: (
                    submit("resume", "Resumed", None) if confirmed else None
                ),
            )
            return
        from ..modals.standing_pause_modal import StandingPauseModal

        self.push_screen(  # type: ignore[attr-defined]
            StandingPauseModal(issue),
            lambda reason: (
                submit("pause", "Paused", reason) if reason is not None else None
            ),
        )

    def _submit_bead_snooze(
        self,
        pane: ArtifactsBeadsPane,
        row: BeadRow,
        choice: BeadSnoozeChoice,
    ) -> None:
        from ..modals.bead_snooze_modal import BeadSnoozeRequest

        if not isinstance(choice, BeadSnoozeRequest):
            self._submit_bead_cancel_snooze(pane, row)
            return
        request = choice

        def mutate(project: Any) -> Issue:
            return project.snooze(
                row.issue.id,
                until=request.until,
                actor=bead_note_author(project),
                plus_ones=request.plus_ones,
                reason=request.reason,
            )

        self._submit_bead_mutation(
            pane,
            row,
            operation="snooze",
            display_name=f"Snooze bead · {row.issue.id}",
            success_message=f"Snoozed {row.issue.id}",
            mutation=mutate,
            commit_operation="snooze",
            # A ready task carries a pending TaskTriage gate, and the point of
            # snoozing is to stop being asked. Settling it here rather than
            # waiting for the reconciler's next tick means the answer is
            # immediate; the reconciler still owns raising the snooze gate.
            settle_triage_reason="bead_status_changed",
        )

    def _submit_bead_cancel_snooze(
        self,
        pane: ArtifactsBeadsPane,
        row: BeadRow,
    ) -> None:
        def mutate(project: Any) -> Issue:
            return project.cancel_snooze(row.issue.id, actor=bead_note_author(project))

        self._submit_bead_mutation(
            pane,
            row,
            operation="snooze-cancel",
            display_name=f"Wake bead · {row.issue.id}",
            success_message=f"Woke {row.issue.id} and returned it to triage",
            mutation=mutate,
            commit_operation="snooze_cancel",
        )

    def action_beads_create(self) -> None:
        pane = self._beads_pane()
        if pane is None:
            return
        project = pane.project_scope
        if project is None:
            self.notify(  # type: ignore[attr-defined]
                "Pick a project before creating a bead", severity="warning"
            )
            return
        snapshot = pane.snapshot
        if snapshot is None or not snapshot.workspace_dirs.get(project):
            self.notify(  # type: ignore[attr-defined]
                "The project workspace is unavailable", severity="warning"
            )
            return
        from ..modals.bead_create_modal import BeadCreateModal, BeadCreateResult

        project_name = snapshot.display_names.get(project, project)

        def dismissed(result: BeadCreateResult | None) -> None:
            if result is not None:
                self._submit_bead_create(pane, project, result)

        self.push_screen(  # type: ignore[attr-defined]
            BeadCreateModal(project_name), dismissed
        )

    def _submit_bead_create(
        self,
        pane: ArtifactsBeadsPane,
        project: str,
        result: BeadCreateResult,
    ) -> None:
        snapshot = pane.snapshot
        workspace = None if snapshot is None else snapshot.workspace_dirs.get(project)
        if not workspace:
            return
        from .proc_actions import TrackedProcResult

        def task() -> TrackedProcResult[Issue]:
            from sase.bead.cli_common import auto_commit_bead_store, bead_store_mutation
            from sase.bead.mutation_commit import require_mutation_commit_message

            with bead_store_mutation(
                auto_commit_bead_store, cwd=Path(workspace)
            ) as mutation:
                issue = mutation.project.create(
                    result.title,
                    IssueType(result.issue_type),
                    description=result.description,
                    size=result.size or None,
                    task_type=result.task_type,
                    task_type_fields=result.task_type_fields,
                    creation_reason=result.creation_reason,
                )
                if result.issue_type == IssueType.TASK.value and result.ready:
                    issue = mutation.project.update(issue.id, status=Status.READY.value)
                mutation.commit(require_mutation_commit_message("create", [issue.id]))
            from sase.bead.relocation import resolve_created_bead_id

            published_id = resolve_created_bead_id(
                issue.id,
                getattr(mutation.publication_outcome, "bead_relocations", ()),
            )
            issue.id = published_id
            return TrackedProcResult(
                True,
                f"Created {result.issue_type} bead {published_id}",
                issue,
            )

        self._submit_beads_task(
            pane,
            project=project,
            bead_id="new",
            operation="create",
            display_name="Create bead",
            workspace=workspace,
            task=task,
        )

    def action_beads_close(self) -> None:
        selected = self._selected_bead()
        if selected is None:
            return
        pane, row = selected
        if row.issue.status is Status.CLOSED:
            self._confirm_bead_reopen(pane, row)
            return
        from ..modals.bead_close_modal import BeadCloseModal, BeadCloseResult

        descendants = unclosed_descendant_ids(row, pane.snapshot)

        def dismissed(result: BeadCloseResult | None) -> None:
            if result is None:
                return
            snapshot = pane.snapshot
            workspace = (
                None if snapshot is None else snapshot.workspace_dirs.get(row.project)
            )
            self._submit_bead_close(
                row.issue,
                row.project,
                workspace,
                result,
                pane=pane,
            )

        self.push_screen(  # type: ignore[attr-defined]
            BeadCloseModal(
                row.issue,
                unclosed_descendants=descendants,
                find_agents=partial(find_agents_to_stop, row.project, row.issue.id),
            ),
            dismissed,
        )

    def _confirm_bead_reopen(self, pane: ArtifactsBeadsPane, row: BeadRow) -> None:
        from ..modals.confirm_action_modal import ConfirmActionModal

        def confirmed(value: bool) -> None:
            if not value:
                return

            def mutate(project: Any) -> Issue:
                issue, _ancestors = project.open(row.issue.id)
                return issue

            self._submit_bead_mutation(
                pane,
                row,
                operation="open",
                display_name=f"Reopen bead · {row.issue.id}",
                success_message=f"Reopened {row.issue.id} and any closed ancestors",
                mutation=mutate,
                commit_operation="open",
            )

        self.push_screen(  # type: ignore[attr-defined]
            ConfirmActionModal(
                "Reopen bead",
                "Reopen this bead? Any closed ancestors above it will also reopen.",
                subject=f"{row.issue.id} · {row.issue.title}",
                confirm_label="Reopen",
            ),
            confirmed,
        )

    def _submit_bead_close(
        self,
        issue: Issue,
        project: str,
        workspace: str | Path | None,
        result: BeadCloseResult,
        pane: ArtifactsBeadsPane | None = None,
    ) -> None:
        if not workspace:
            self.notify(  # type: ignore[attr-defined]
                "The project workspace is unavailable", severity="warning"
            )
            return
        workspace_text = str(workspace)
        from .proc_actions import TrackedProcResult

        def mutate(store_project: Any) -> Issue:
            from sase.bead.epic_symbols import (
                raise_if_leftover_epic_symbols,
                raise_if_surviving_flag_definition,
            )

            issues = [store_project.show(issue.id)]
            start = Path(workspace_text)
            raise_if_leftover_epic_symbols(issues, start=start)
            raise_if_surviving_flag_definition(
                issues, start=start, start_source="local"
            )
            store_project.close(
                [issue.id],
                reason=result.reason,
                resolution=result.resolution,
                force=result.force,
                note=result.note,
                author=bead_note_author(store_project) if result.note else None,
                keep_agents=result.keep_agents,
            )
            return store_project.show(issue.id)

        def task() -> TrackedProcResult[_ClosedBead]:
            from sase.bead.cancel_agents import beads_that_stop_agents
            from sase.bead.cli_common import auto_commit_bead_store, bead_store_mutation
            from sase.bead.close_gate_settle import settle_closed_task_bead_gates
            from sase.bead.mutation_commit import close_mutation_commit_message
            from sase.bead.runs import delivered_bead_ids

            with bead_store_mutation(
                auto_commit_bead_store, cwd=Path(workspace_text)
            ) as store_mutation:
                closed = mutate(store_mutation.project)
                outcome = store_mutation.project.last_mutation_outcome
                commit_message = close_mutation_commit_message(outcome)
                if commit_message is not None:
                    store_mutation.commit(commit_message)
            closed_ids = _close_outcome_ids(outcome, "closed_ids")
            closed_tasks = _closed_task_ids(outcome, closed_ids)
            settle_closed_task_bead_gates(project, closed_tasks, source="ace")
            payload = _ClosedBead(
                store_mutation.project.beads_dir,
                beads_that_stop_agents(
                    [closed], closed_ids, keep_agents=result.keep_agents
                ),
                settled_gates=bool(closed_tasks),
            )
            message = f"Closed {issue.id}"
            if delivered := delivered_bead_ids(outcome):
                message += f", delivering {' '.join(delivered)}"
            return TrackedProcResult(True, message, payload)

        def completed(completion: Any) -> None:
            if completion.success and completion.payload.stopping:
                self._stop_agents_of_canceled(
                    project, workspace_text, completion.payload
                )
            if pane is not None:
                pane.request_explicit_refresh()
            from ._stranded_resolve_actions import schedule_stranded_resolve_refresh

            schedule_stranded_resolve_refresh(self, project)
            if completion.success and completion.payload.settled_gates:
                refresh = getattr(self, "_refresh_notification_count", None)
                if callable(refresh):
                    refresh()

        self._submit_session_worker(  # type: ignore[attr-defined]
            "bead-close",
            task,
            display_name=f"Close bead · {issue.id}",
            cl_name=issue.id,
            project_file=workspace_text,
            dedup_key=f"beads:close:{project}:{issue.id}",
            on_complete=completed,
        )

    def _stop_agents_of_canceled(
        self, project: str, workspace: str, closed: _ClosedBead
    ) -> None:
        """Do what ``sase bead close -R canceled`` does once the close is saved.

        A worker of its own, because agents take a while to stop. What is not
        done when it ends is finished by the ``bead_cancel_checks`` job.
        """
        [bead_id] = closed.stopping
        from .proc_actions import TrackedProcResult

        def stop() -> TrackedProcResult[None]:
            from sase.bead.cancel_agents import stop_agents_of_canceled

            lines = stop_agents_of_canceled(
                project, closed.stopping, closed.beads_dir, name_snapshots=False
            )
            return TrackedProcResult(True, "\n".join(lines))

        def completed(completion: Any) -> None:
            self.notify(  # type: ignore[attr-defined]
                completion.message,
                title=f"Canceled {bead_id}",
                severity="information" if completion.success else "error",
                markup=False,
            )

        self._submit_session_worker(  # type: ignore[attr-defined]
            "bead-stop-agents",
            stop,
            display_name=f"Stop agents · {bead_id}",
            cl_name=bead_id,
            project_file=workspace,
            dedup_key=f"beads:stop-agents:{project}:{bead_id}",
            on_complete=completed,
        )


@dataclass(frozen=True)
class _ClosedBead:
    """What a finished close leaves to do."""

    beads_dir: Path
    stopping: Sequence[str]
    """The bead whose agents have to stop, or nothing."""
    settled_gates: bool
    """Whether a task closed, so that its gate is gone from the inbox."""


def find_agents_to_stop(project: str, bead_id: str) -> BeadAgentsReport:
    """Return whom canceling *bead_id* would stop. Blocks for seconds."""
    from sase.agent.bead_stop import preview_bead_agents

    return preview_bead_agents(project, [bead_id])


def _close_outcome_ids(outcome: Mapping[str, object] | None, field: str) -> list[str]:
    if not isinstance(outcome, Mapping):
        return []
    raw = outcome.get(field)
    if not isinstance(raw, list):
        return []
    return [str(value) for value in raw]


def _closed_task_ids(
    outcome: Mapping[str, object], closed_ids: Sequence[str]
) -> list[str]:
    """Return every task that one close closed, asked for or not."""
    issues = outcome.get("issues")
    if not isinstance(issues, list):
        return []
    return [
        str(issue["id"])
        for issue in issues
        if issue["id"] in closed_ids and issue["issue_type"] == IssueType.TASK.value
    ]
