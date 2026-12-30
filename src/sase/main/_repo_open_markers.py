"""Record an opened checkout as this run's own work or as an observation."""

from __future__ import annotations

from datetime import UTC, datetime
import os
from pathlib import Path
import shlex
import sys

from sase._linked_repo_markers import mark_opened_repo_memory_prompted
from sase._observed_repo_markers import (
    ObservedOpen,
    ObservedRepoRecord,
    OpenedCheckout,
    classify_observed_open,
    mark_observed_repo_memory_prompted,
    record_observed_repo,
)
from sase.external_repos import ExternalRepoRefError, parse_external_repo_ref
from sase.linked_repos import (
    OpenedRepoKind,
    record_opened_external_repo,
    record_opened_linked_repo,
)

from .workspace_handler_context import ProjectContext


def record_opened_checkout(
    ctx: ProjectContext,
    *,
    name: str,
    kind: OpenedRepoKind,
    path: str,
    workspace_num: int,
    reason: str,
) -> None:
    """Marker-record one open for the current run, if there is one.

    A checkout in the run's own workspace becomes finalizer scope. A checkout in
    any other workspace is only observed, which stderr says at once so the agent
    does not edit work it cannot commit.
    """
    artifact_root = _run_artifact_root()
    if artifact_root is None:
        return
    opened_at = datetime.now(tz=UTC).isoformat()
    observed = _classify(
        ctx,
        kind=kind,
        path=path,
        workspace_num=workspace_num,
        artifact_root=artifact_root,
    )
    if observed is None:
        record = (
            record_opened_linked_repo
            if kind == "linked"
            else record_opened_external_repo
        )
        record(name, path, reason=reason, opened_at=opened_at)
        return

    record_observed_repo(
        artifact_root,
        ObservedRepoRecord(
            name=name,
            kind=kind,
            workspace_dir=path,
            workspace_num=workspace_num,
            run_workspace_num=observed.run_workspace_num,
            reason=reason.strip(),
            opened_at=opened_at,
            ref=name if kind == "external" else None,
        ),
    )
    print(
        _observed_open_note(
            ctx, observed, name=name, path=path, workspace_num=workspace_num
        ),
        file=sys.stderr,
    )


def mark_opened_checkout_memory_prompted(
    path: str,
    *,
    name: str,
    target_project: str | None = None,
) -> None:
    """Record on the run's owned or observed open marker that memory was prompted."""
    artifact_root = _run_artifact_root()
    if artifact_root is None:
        return
    if mark_opened_repo_memory_prompted(
        artifact_root,
        name,
        workspace_dir=path,
        target_project=target_project,
    ):
        return
    mark_observed_repo_memory_prompted(
        artifact_root,
        path,
        target_project=target_project,
    )


def is_observed_checkout(
    ctx: ProjectContext,
    *,
    kind: OpenedRepoKind,
    path: str,
    workspace_num: int,
) -> bool:
    """Whether opening *path* only observes another workspace's checkout."""
    artifact_root = _run_artifact_root()
    return artifact_root is not None and (
        _classify(
            ctx,
            kind=kind,
            path=path,
            workspace_num=workspace_num,
            artifact_root=artifact_root,
        )
        is not None
    )


def open_host_project(ctx: ProjectContext) -> str:
    """Return the project whose workspace number an open of *ctx* refers to."""
    from sase.bead.project_name import infer_project_name_from_cwd

    host_primary = ctx.linked_host_primary_workspace_dir
    if host_primary:
        inferred = infer_project_name_from_cwd(host_primary)
        if inferred:
            return inferred

    spec_project = Path(ctx.project_file).parent.name.strip()
    if spec_project and spec_project != ctx.project_name:
        return spec_project
    inferred = infer_project_name_from_cwd()
    if inferred and inferred != ctx.project_name:
        return inferred
    return spec_project or ctx.project_name


def _run_artifact_root() -> Path | None:
    """Return the run's artifact root; detached commands have none by design."""
    artifacts_dir = os.environ.get("SASE_ARTIFACTS_DIR")
    if not artifacts_dir:
        return None
    return Path(artifacts_dir).expanduser().resolve(strict=False)


def _classify(
    ctx: ProjectContext,
    *,
    kind: OpenedRepoKind,
    path: str,
    workspace_num: int,
    artifact_root: Path,
) -> ObservedOpen | None:
    host_primary = ctx.linked_host_primary_workspace_dir
    if host_primary is None and kind == "external" and not ctx.is_sibling:
        # An external open's context is the host itself. A linked repo's context
        # is not: without a recorded host, its own primary proves nothing.
        host_primary = ctx.primary_workspace_dir
    return classify_observed_open(
        OpenedCheckout(
            path=path,
            workspace_num=workspace_num,
            host_project_file=ctx.project_file,
            host_primary_dir=host_primary,
            machine_scoped=ctx.is_machine_scoped_repo,
        ),
        artifact_root,
    )


def _observed_open_note(
    ctx: ProjectContext,
    observed: ObservedOpen,
    *,
    name: str,
    path: str,
    workspace_num: int,
) -> str:
    opened_label = _workspace_label(workspace_num)
    run_label = _workspace_label(observed.run_workspace_num)
    if observed.same_project is False:
        opened_label += f" of project {_project_label(open_host_project(ctx))!r}"
        run_label += " of this run's project"
        if observed.run_project_file:
            run_key = Path(observed.run_project_file).parent.name
            run_label += f" {_project_label(run_key)!r}"
    else:
        run_label += ", where this run works"
    note = (
        f"Note: {path} belongs to {opened_label}, not {run_label}. Use this "
        "checkout for reading: edits there are not committed for this run."
    )
    if not _ref_is_portable(name, observed):
        return note
    location = (
        f" from {observed.run_checkout_dir}"
        if observed.run_checkout_dir
        else " from this run's workspace"
    )
    command = f'sase repo open {shlex.quote(name)} -r "<reason>"'
    return f"{note} To make changes, run `{command}`{location}."


def _ref_is_portable(name: str, observed: ObservedOpen) -> bool:
    """Whether *name* opens the same repository from the run's own workspace.

    Another project can configure a bare name differently. A provider ref such
    as ``gh:owner/repo`` means the same repository everywhere.
    """
    if observed.same_project:
        return True
    try:
        parse_external_repo_ref(name)
    except ExternalRepoRefError:
        return False
    return True


def _workspace_label(workspace_num: int) -> str:
    return (
        "the primary checkout" if workspace_num <= 1 else f"workspace #{workspace_num}"
    )


def _project_label(project_key: str) -> str:
    from sase.project_display_names import project_display_name_for

    return project_display_name_for(project_key)


__all__ = [
    "is_observed_checkout",
    "mark_opened_checkout_memory_prompted",
    "open_host_project",
    "record_opened_checkout",
]
