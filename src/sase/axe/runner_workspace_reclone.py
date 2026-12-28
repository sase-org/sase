"""Re-creation retry around axe workspace preparation."""

from collections.abc import Callable

from sase.axe.runner_workspace_errors import WorkspacePreparationError
from sase.axe.runner_workspace_protection import quarantine_preparation_error


def prepare_workspace_with_reclone(
    prepare: Callable[..., None],
    *,
    workspace_dir: str,
    workspace_num: int,
    cl_name: str,
    update_target: str,
    project_basename: str = "",
    backup_suffix: str = "ace",
    project_file: str | None = None,
    after_recreate: Callable[[], None] | None = None,
) -> None:
    """Prepare the checkout, re-creating it once when in-place healing fails.

    Runs *prepare* (the caller's ``prepare_workspace`` entry point, kept as a
    parameter so each caller's patch surface stays intact) with self-heal for
    numbered workspaces. When it raises a re-creation-eligible
    :class:`WorkspacePreparationError`, the managed checkout is rescued and
    re-materialized from the primary checkout, *after_recreate* re-enters the
    new checkout (chdir, derived environment, occupancy re-check), and
    *prepare* runs once more. A second failure propagates to the caller.

    Fetch and network failures are never eligible and propagate immediately,
    as does every failure for the primary checkout (``workspace_num <= 1``).

    When a numbered checkout holds contents a snapshot can never save, the
    slot is also recorded as refused so later launches skip it. Every other
    snapshot failure leaves the slot available for another attempt.
    """
    from sase.workspace_provider.slot_refusal import refusal_project_key
    from sase.workspace_provider.snapshot import UnsavableContentError
    from sase.workspace_provider.utils import recreate_managed_workspace

    def refused(exc: RuntimeError, detail: str, step: str) -> RuntimeError:
        # Only the direct cause counts. A nested repository's failure reaches
        # here wrapped in NestedPreservationError and is not this checkout's.
        if workspace_num <= 1 or not isinstance(exc.__cause__, UnsavableContentError):
            return exc
        return quarantine_preparation_error(
            detail,
            workspace_dir=workspace_dir,
            workspace_num=workspace_num,
            project=refusal_project_key(project_file, project_basename),
            affected_repo=workspace_dir,
            step=step,
        )

    def prepare_once() -> None:
        try:
            prepare(
                workspace_dir,
                cl_name,
                update_target,
                backup_suffix=backup_suffix,
                project_basename=project_basename,
                self_heal=workspace_num > 1,
                workspace_num=workspace_num,
            )
        except WorkspacePreparationError as exc:
            error = refused(exc, exc.reason, exc.step)
            if error is exc:
                raise
            raise error from exc

    try:
        prepare_once()
        return
    except WorkspacePreparationError as exc:
        if not exc.reclone_eligible or workspace_num <= 1:
            raise
        print(
            f"Workspace #{workspace_num} could not be repaired in place "
            f"({exc.reason}); re-creating it from the primary checkout..."
        )
    try:
        recreate_managed_workspace(
            workspace_dir, workspace_num, project_file=project_file
        )
    except RuntimeError as exc:
        error = refused(exc, str(exc), "reclone")
        if error is exc:
            raise
        raise error from exc
    if after_recreate is not None:
        after_recreate()
    prepare_once()


__all__ = ["prepare_workspace_with_reclone"]
