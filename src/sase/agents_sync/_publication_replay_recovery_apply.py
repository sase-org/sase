"""Reset unpublished replay and republish preserved owner snapshots."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import shutil
from typing import Any

from sase.agents_sync._publication_replay_recovery_backup import (
    research_layout_directory_divergences,
)
from sase.agents_sync._publication_replay_recovery_merge import merge_runs
from sase.agents_sync._publication_replay_recovery_runs import (
    lane_histories_from_backup,
    runs_from_backup,
    runs_from_snapshot,
)
from sase.agents_sync._publication_replay_recovery_support import (
    ReplayBaseRun,
    git_text,
    read_merge_base_runs,
)
from sase.agents_sync._publication_replay_recovery_types import (
    COMPLETE_STAGE,
    OBJECTS_DIR,
    PRESERVED_DIR,
    ReplayRecoveryReport,
    error_report,
    read_progress,
    report_from_state,
    write_progress,
)
from sase.agents_sync.git import GitBytesRunner, GitRunner
from sase.agents_sync.git_sync_ops import abort_agents_rebase, agents_git_error
from sase.agents_sync.git_sync_transaction import sync_project_locked
from sase.agents_sync.inventory import InventoryRun, ProjectHoodInventory
from sase.agents_sync.io import AgentsSyncFormatError
from sase.agents_sync.models import ExportCounts, ProjectTarget
from sase.agents_sync.prompt_archive.archive_objects import ARCHIVE_OBJECT_ROOT
from sase.agents_sync.publication_planning import plan_targeted_hoods
from sase.agents_sync.publication_hoods import publication_hood, sharded_hood_root
from sase.agents_sync.publication_validation import snapshot_path
from sase.agents_sync.v2_io import apply_payload_atomic, read_hood_snapshot
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.core.agent_publication_recovery import (
    REPLAY_APPLY_ACTION_APPLY,
    ReplayPathClassification,
)


def apply_replay(
    target: ProjectTarget,
    owner: AgentOwnerIdentity,
    expected_head: str,
    backup_root: Path,
    observed: dict[str, Any],
    progress: dict[str, Any],
    hoods: tuple[str, ...],
    classified: ReplayPathClassification | None,
    refused: tuple[str, ...],
    git_runner: GitRunner,
    git_bytes_runner: GitBytesRunner,
    merge_base: str | None,
    mutation_started: bool,
) -> ReplayRecoveryReport:
    repo = target.sidecar_path
    base_runs = read_merge_base_runs(repo, owner, hoods, merge_base, git_bytes_runner)
    if not mutation_started:
        abort_agents_rebase(repo, git_runner)
        reset = git_runner(
            repo,
            ["reset", "--hard", "@{upstream}"],
            op="agents_sync.replay_reset",
        )
        if reset.returncode != 0:
            return error_report(
                target,
                expected_head,
                backup_root,
                True,
                agents_git_error("could not reset unpublished replay", reset),
                observed=observed,
                classified=classified,
                hoods=hoods,
                refused=refused,
            )
        write_progress(backup_root, {**progress, "stage": "reset"})
    _restore_pending_objects(repo, backup_root)
    write_progress(
        backup_root,
        {**(read_progress(backup_root) or progress), "stage": "replaying"},
    )
    preserved_runs = runs_from_backup(backup_root, owner, hoods)

    def integrate_export_pass(
        pass_target: ProjectTarget,
        pass_repo: Path,
        pass_owner: AgentOwnerIdentity,
        pass_git_runner: GitRunner,
    ) -> ExportCounts:
        return _replay_export_pass(
            pass_target,
            pass_repo,
            pass_owner,
            pass_git_runner,
            backup_root=backup_root,
            hoods=hoods,
            preserved_runs=preserved_runs,
            base_runs=base_runs,
        )

    outcome = sync_project_locked(target, owner, git_runner, integrate_export_pass)
    if outcome.error:
        return error_report(
            target,
            expected_head,
            backup_root,
            True,
            outcome.error,
            observed=observed,
            classified=classified,
            hoods=hoods,
            refused=refused,
            outcome=outcome,
        )
    completed_head = git_text(repo, git_runner, ["rev-parse", "HEAD"], "replay_head")
    write_progress(
        backup_root,
        {
            **(read_progress(backup_root) or progress),
            "stage": COMPLETE_STAGE,
            "completed_head": completed_head,
        },
    )
    return replace(
        report_from_state(
            target,
            expected_head,
            backup_root,
            True,
            observed,
            read_progress(backup_root),
            classified,
            hoods,
            refused,
            REPLAY_APPLY_ACTION_APPLY,
            outcome,
        ),
        stage=COMPLETE_STAGE,
    )


def _replay_export_pass(
    target: ProjectTarget,
    repo: Path,
    owner: AgentOwnerIdentity,
    git_runner: GitRunner,
    *,
    backup_root: Path,
    hoods: tuple[str, ...],
    preserved_runs: tuple[InventoryRun, ...],
    base_runs: dict[str, ReplayBaseRun],
) -> ExportCounts:
    del git_runner
    if any(sharded_hood_root(hood) == "research" for hood in hoods):
        divergences = research_layout_directory_divergences(
            backup_root / PRESERVED_DIR,
            repo,
            owner,
        )
        if divergences:
            raise AgentsSyncFormatError("; ".join(divergences))
    live_runs: list[InventoryRun] = []
    live_hoods = set(hoods)
    if any(sharded_hood_root(hood) == "research" for hood in live_hoods):
        hood_root = (
            repo / "users" / owner.username / "machines" / owner.machine_name / "hoods"
        )
        if hood_root.is_dir():
            live_hoods.update(
                child.name
                for child in hood_root.iterdir()
                if sharded_hood_root(child.name) == "research"
                and (child / "snapshot.json").is_file()
            )
    for hood in sorted(live_hoods):
        snapshot_file = repo / snapshot_path(owner, hood)
        if not snapshot_file.is_file():
            continue
        live_runs.extend(runs_from_snapshot(read_hood_snapshot(snapshot_file), repo))
    merged = merge_runs(preserved_runs, tuple(live_runs), base_runs)
    if not merged:
        return ExportCounts()
    lane_histories = lane_histories_from_backup(backup_root, owner, hoods)
    inventory = ProjectHoodInventory(
        owner, target.project_key, merged, lane_commits=lane_histories
    )
    if hoods:
        selected_hoods = {hood for hood in hoods if hood != "research"}
        if "research" in hoods:
            selected_hoods.update(
                local_hood
                for run in merged
                if sharded_hood_root(local_hood := publication_hood(run.local_name))
                == "research"
            )
        selected = tuple(sorted(selected_hoods))
    else:
        selected = inventory.eligible_hoods()
    payload, published = plan_targeted_hoods(target, repo, inventory, selected, owner)
    if payload or published.deleted_paths:
        apply_payload_atomic(repo, payload, deletions=published.deleted_paths)
    _verify_preserved_replayed(repo, owner, selected, preserved_runs)
    return ExportCounts(
        diagnostics=published.diagnostics,
        hoods_published=published.hoods_published,
        hoods_refreshed=published.hoods_refreshed,
        hoods_unchanged=published.hoods_unchanged,
        agent_sessions_published=published.agent_sessions_published,
        runs_published=published.runs_published,
        withheld_runs=published.withheld_runs,
        withheld_hoods=published.withheld_hoods,
    )


def _restore_pending_objects(repo: Path, backup_root: Path) -> None:
    objects_root = backup_root / OBJECTS_DIR
    source = objects_root / ARCHIVE_OBJECT_ROOT
    if not source.is_dir():
        source = objects_root
    if not source.is_dir():
        return
    for path in source.rglob("*"):
        if not path.is_file():
            continue
        relative = path.relative_to(objects_root).as_posix()
        if not relative.startswith(f"{ARCHIVE_OBJECT_ROOT}/"):
            relative = f"{ARCHIVE_OBJECT_ROOT}/{path.name}"
        destination = repo / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists():
            shutil.copy2(path, destination)


def _verify_preserved_replayed(
    repo: Path,
    owner: AgentOwnerIdentity,
    selected: tuple[str, ...],
    preserved_runs: tuple[InventoryRun, ...],
) -> None:
    """Refuse to report success unless every preserved run reached an output."""

    expected = {run.global_name for run in preserved_runs}
    if not expected:
        return
    published: set[str] = set()
    for hood in selected:
        snapshot_file = repo / snapshot_path(owner, hood)
        if not snapshot_file.is_file():
            continue
        snapshot = read_hood_snapshot(snapshot_file)
        published.update(run.global_name for run in snapshot.runs)
    missing = sorted(expected - published)
    if missing:
        raise AgentsSyncFormatError(
            "replay output is missing preserved runs: " + ", ".join(missing)
        )
