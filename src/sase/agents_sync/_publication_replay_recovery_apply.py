"""Reset unpublished replay and republish preserved owner snapshots."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import shutil
from typing import Any

from sase.agents_sync._publication_replay_recovery_backup import (
    research_layout_directory_divergences,
)
from sase.agents_sync._publication_replay_recovery_support import (
    ReplayBaseRun,
    file_bytes,
    git_text,
    read_merge_base_runs,
    replay_value_bytes,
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
from sase.agents_sync.inventory_models import (
    InventoryLaneCommitHistory,
    InventoryRelationship,
)
from sase.agents_sync.io import AgentsSyncFormatError
from sase.agents_sync.models import ExportCounts, ProjectTarget
from sase.agents_sync.prompt_archive.archive_objects import ARCHIVE_OBJECT_ROOT
from sase.agents_sync.publication_planning import plan_targeted_hoods
from sase.agents_sync.publication_hoods import publication_hood, sharded_hood_root
from sase.agents_sync.publication_validation import snapshot_path
from sase.agents_sync.v2_io import apply_payload_atomic, read_hood_snapshot
from sase.agents_sync.v2_models import V2HoodSnapshot
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.core.agent_publication_recovery import (
    REPLAY_APPLY_ACTION_APPLY,
    REPLAY_BYTES_KEEP_CURRENT,
    REPLAY_BYTES_KEEP_PREVIOUS,
    REPLAY_BYTES_REFUSE,
    REPLAY_HOOD_ACTION_MERGE,
    ReplayByteDivergenceDecision,
    ReplayHoodMergeDecision,
    ReplayPathClassification,
    decide_replay_byte_divergence,
    decide_replay_hood_merge,
)
from sase.plan_chain import AGENT_SESSION_KEY, agent_session_value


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
    preserved_runs = _runs_from_backup(backup_root, owner, hoods)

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
        live_runs.extend(_runs_from_snapshot(read_hood_snapshot(snapshot_file), repo))
    merged = _merge_runs(preserved_runs, tuple(live_runs), base_runs)
    if not merged:
        return ExportCounts()
    lane_histories = _lane_histories_from_backup(backup_root, owner, hoods)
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


def _runs_from_backup(
    backup_root: Path,
    owner: AgentOwnerIdentity,
    hoods: tuple[str, ...],
) -> tuple[InventoryRun, ...]:
    preserved = backup_root / PRESERVED_DIR
    runs: list[InventoryRun] = []
    for hood in hoods:
        relative = snapshot_path(owner, hood)
        snapshot_file = preserved / relative
        if not snapshot_file.is_file():
            continue
        snapshot = read_hood_snapshot(snapshot_file)
        merge: ReplayHoodMergeDecision = decide_replay_hood_merge(
            local_owner_username=owner.username,
            local_owner_machine=owner.machine_name,
            local_hood=hood,
            upstream_owner_username=snapshot.owner.username,
            upstream_owner_machine=snapshot.owner.machine_name,
            upstream_hood=snapshot.local_hood,
        )
        if merge.action != REPLAY_HOOD_ACTION_MERGE:
            raise AgentsSyncFormatError(merge.reason)
        runs.extend(_runs_from_snapshot(snapshot, preserved))
    return tuple(runs)


def _runs_from_snapshot(
    snapshot: V2HoodSnapshot, payload_root: Path
) -> tuple[InventoryRun, ...]:
    runs: list[InventoryRun] = []
    for run in snapshot.runs:
        files = dict(run.files)
        runs.append(
            InventoryRun(
                run.source_run_id,
                run.local_name,
                run.global_name,
                run.state,
                run.started_at,
                run.finished_at,
                run.dismissed_at,
                run.metadata,
                run.commits,
                _payload_bytes(payload_root, files, "prompt"),
                _payload_bytes(payload_root, files, "chat"),
                _text(agent_session_value(dict(run.metadata)))
                or _text(dict(run.metadata).get(AGENT_SESSION_KEY)),
                _text(dict(run.metadata).get("agent_clan")),
                _relationships_for(snapshot, run.source_run_id),
                run.started_at or run.source_run_id,
                _payload_bytes(payload_root, files, "embedded_workflows"),
                _payload_bytes(payload_root, files, "prompt_steps"),
                "replay-backup",
            )
        )
    return tuple(runs)


def _merge_runs(
    preserved: tuple[InventoryRun, ...],
    live: tuple[InventoryRun, ...],
    base_runs: dict[str, ReplayBaseRun],
) -> tuple[InventoryRun, ...]:
    by_id: dict[str, InventoryRun] = {run.source_run_id: run for run in live}
    for run in preserved:
        existing = by_id.get(run.source_run_id)
        if existing is None:
            by_id[run.source_run_id] = run
            continue
        chosen = _choose_run_bytes(existing, run, base_runs.get(run.global_name))
        by_id[run.source_run_id] = chosen
    return tuple(by_id.values())


def _choose_run_bytes(
    current: InventoryRun,
    previous: InventoryRun,
    base_run: ReplayBaseRun | None,
) -> InventoryRun:
    # ``current`` is the live post-reset run, ``previous`` the preserved
    # unpublished run. Payload bytes merge through the audited byte decision
    # in both branches; scalar identity fields refuse true conflicts.
    if base_run is None:
        metadata = _choose_replay_value(
            previous.metadata,
            current.metadata,
            None,
            current.global_name,
            "metadata",
        )
        return replace(
            current,
            state=_choose_replay_value(
                previous.state,
                current.state,
                None,
                current.global_name,
                "state",
            ),
            started_at=_choose_replay_value(
                previous.started_at,
                current.started_at,
                None,
                current.global_name,
                "started_at",
            ),
            finished_at=_choose_replay_value(
                previous.finished_at,
                current.finished_at,
                None,
                current.global_name,
                "finished_at",
            ),
            dismissed_at=_choose_replay_value(
                previous.dismissed_at,
                current.dismissed_at,
                None,
                current.global_name,
                "dismissed_at",
            ),
            metadata=metadata,  # type: ignore[arg-type]
            commits=_merge_commit_histories(current.commits, previous.commits),
            prompt_bytes=_choose_payload_bytes(
                current.prompt_bytes,
                previous.prompt_bytes,
                current.global_name,
                "prompt_bytes",
            ),
            chat_bytes=_choose_payload_bytes(
                current.chat_bytes,
                previous.chat_bytes,
                current.global_name,
                "chat_bytes",
            ),
            embedded_workflows_bytes=_choose_payload_bytes(
                current.embedded_workflows_bytes,
                previous.embedded_workflows_bytes,
                current.global_name,
                "embedded_workflows_bytes",
            ),
            prompt_steps_bytes=_choose_payload_bytes(
                current.prompt_steps_bytes,
                previous.prompt_steps_bytes,
                current.global_name,
                "prompt_steps_bytes",
            ),
            agent_session_name=_merge_optional_identity(
                current.agent_session_name,
                previous.agent_session_name,
                current.global_name,
                "agent_session_name",
            ),
            clan_name=_merge_optional_identity(
                current.clan_name,
                previous.clan_name,
                current.global_name,
                "clan_name",
            ),
            relationships=_merge_relationship_rows(
                current.relationships,
                previous.relationships,
                current.global_name,
            ),
            timestamp=_choose_replay_value(
                previous.timestamp,
                current.timestamp,
                None,
                current.global_name,
                "timestamp",
            ),
        )
    base_record = base_run.record
    metadata = _choose_replay_value(
        previous.metadata,
        current.metadata,
        base_record.metadata,
        current.global_name,
        "metadata",
    )
    metadata_values = dict(metadata)  # type: ignore[arg-type]
    started_at = _choose_replay_value(
        previous.started_at,
        current.started_at,
        base_record.started_at,
        current.global_name,
        "started_at",
    )
    return replace(
        current,
        state=_choose_replay_value(
            previous.state,
            current.state,
            base_record.state,
            current.global_name,
            "state",
        ),
        started_at=started_at,
        finished_at=_choose_replay_value(
            previous.finished_at,
            current.finished_at,
            base_record.finished_at,
            current.global_name,
            "finished_at",
        ),
        dismissed_at=_choose_replay_value(
            previous.dismissed_at,
            current.dismissed_at,
            base_record.dismissed_at,
            current.global_name,
            "dismissed_at",
        ),
        metadata=metadata,  # type: ignore[arg-type]
        commits=_merge_commit_histories(current.commits, previous.commits),
        prompt_bytes=_choose_payload_bytes(
            current.prompt_bytes,
            previous.prompt_bytes,
            current.global_name,
            "prompt_bytes",
            base=base_run.payloads.get("prompt"),
        ),
        chat_bytes=_choose_payload_bytes(
            current.chat_bytes,
            previous.chat_bytes,
            current.global_name,
            "chat_bytes",
            base=base_run.payloads.get("chat"),
        ),
        embedded_workflows_bytes=_choose_payload_bytes(
            current.embedded_workflows_bytes,
            previous.embedded_workflows_bytes,
            current.global_name,
            "embedded_workflows_bytes",
            base=base_run.payloads.get("embedded_workflows"),
        ),
        prompt_steps_bytes=_choose_payload_bytes(
            current.prompt_steps_bytes,
            previous.prompt_steps_bytes,
            current.global_name,
            "prompt_steps_bytes",
            base=base_run.payloads.get("prompt_steps"),
        ),
        agent_session_name=_merge_optional_identity(
            _text(agent_session_value(metadata_values))
            or _text(metadata_values.get(AGENT_SESSION_KEY)),
            previous.agent_session_name,
            current.global_name,
            "agent_session_name",
        ),
        clan_name=_merge_optional_identity(
            _text(metadata_values.get("agent_clan")),
            previous.clan_name,
            current.global_name,
            "clan_name",
        ),
        relationships=_merge_relationship_rows(
            current.relationships,
            previous.relationships,
            current.global_name,
        ),
        timestamp=started_at or current.source_run_id,
    )


def _merge_commit_histories(
    current: tuple[Any, ...], previous: tuple[Any, ...]
) -> tuple[Any, ...]:
    """Union content-addressed commit histories deterministically."""

    by_sha = {commit.sha: commit for commit in (*previous, *current)}
    return tuple(
        sorted(by_sha.values(), key=lambda item: (item.committed_at, item.sha))
    )


def _merge_optional_identity(
    current: str | None,
    previous: str | None,
    run_name: str,
    field: str,
) -> str | None:
    """Fill an empty session/clan identity; refuse genuine conflicts."""

    if current and previous and current != previous:
        raise AgentsSyncFormatError(
            f"{run_name} {field} conflicts: {previous!r} != {current!r}"
        )
    return current or previous


def _merge_relationship_rows(
    current: tuple[InventoryRelationship, ...],
    previous: tuple[InventoryRelationship, ...],
    run_name: str,
) -> tuple[InventoryRelationship, ...]:
    """Union preserved and live relationships; refuse competing one-to-one edges."""

    targets_by_kind: dict[str, set[tuple[str, str]]] = {}
    for relation in (*current, *previous):
        targets_by_kind.setdefault(relation.kind, set()).add(
            (relation.target_kind, relation.target)
        )
    for kind, targets in targets_by_kind.items():
        if kind != "wait" and len(targets) > 1:
            raise AgentsSyncFormatError(
                f"{run_name} conflicting {kind} relationships: {sorted(targets)}"
            )
    required_by_edge: dict[tuple[str, str, str], bool] = {}
    owner_by_edge: dict[tuple[str, str, str], AgentOwnerIdentity | None] = {}
    for relation in (*current, *previous):
        key = (relation.kind, relation.target_kind, relation.target)
        required_by_edge[key] = required_by_edge.get(key, False) or relation.required
        existing_owner = owner_by_edge.get(key)
        if existing_owner is None:
            owner_by_edge[key] = relation.target_owner
        elif (
            relation.target_owner is not None
            and relation.target_owner != existing_owner
        ):
            raise AgentsSyncFormatError(
                f"{run_name} conflicting {relation.kind} target owner for "
                f"{relation.target!r}: {existing_owner!r} != {relation.target_owner!r}"
            )
    return tuple(
        InventoryRelationship(
            kind,
            target,
            target_kind,
            required,
            target_owner=owner_by_edge[kind, target_kind, target],
        )
        for (kind, target_kind, target), required in sorted(required_by_edge.items())
    )


def _lane_histories_from_backup(
    backup_root: Path,
    owner: AgentOwnerIdentity,
    hoods: tuple[str, ...],
) -> tuple[InventoryLaneCommitHistory, ...]:
    """Rebuild session lane histories from preserved snapshot containers."""

    prefix = f"{owner.username}.{owner.machine_name}."
    commits_by_lane: dict[str, dict[str, Any]] = {}
    for hood in hoods:
        snapshot_file = backup_root / PRESERVED_DIR / snapshot_path(owner, hood)
        if not snapshot_file.is_file():
            continue
        snapshot = read_hood_snapshot(snapshot_file)
        for container in snapshot.containers:
            if container.kind != "session" or not container.commits:
                continue
            if not container.global_name.startswith(prefix):
                continue
            lane = container.global_name[len(prefix) :]
            if not lane:
                continue
            commits = commits_by_lane.setdefault(lane, {})
            commits.update({commit.sha: commit for commit in container.commits})
    return tuple(
        InventoryLaneCommitHistory(
            lane,
            True,
            tuple(
                sorted(commits.values(), key=lambda item: (item.committed_at, item.sha))
            ),
        )
        for lane, commits in sorted(commits_by_lane.items())
    )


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


def _choose_replay_value(
    local_value: Any,
    upstream_value: Any,
    base_value: Any,
    run_name: str,
    field: str,
) -> Any:
    decision: ReplayByteDivergenceDecision = decide_replay_byte_divergence(
        _replay_field_bytes(local_value, field),
        _replay_field_bytes(upstream_value, field),
        base=_replay_field_bytes(base_value, field),
    )
    if decision.action == REPLAY_BYTES_REFUSE:
        raise AgentsSyncFormatError(f"{run_name} {field} {decision.reason}")
    if decision.action == REPLAY_BYTES_KEEP_CURRENT:
        return local_value
    return upstream_value


def _replay_field_bytes(value: Any, field: str) -> bytes:
    if field == "metadata":
        value = dict(value)
    elif field == "commits":
        value = [item.to_json_dict() for item in value]
    return replay_value_bytes(value)


def _choose_payload_bytes(
    current_bytes: bytes | None,
    previous_bytes: bytes | None,
    run_name: str,
    field: str,
    *,
    base: bytes | None = None,
) -> bytes | None:
    if current_bytes is None and previous_bytes is None:
        return None
    decision: ReplayByteDivergenceDecision = decide_replay_byte_divergence(
        previous_bytes or b"",
        current_bytes or b"",
        base=base,
    )
    if decision.action == REPLAY_BYTES_REFUSE:
        raise AgentsSyncFormatError(f"{run_name} {field} {decision.reason}")
    if decision.action == REPLAY_BYTES_KEEP_CURRENT:
        return previous_bytes
    if decision.action == REPLAY_BYTES_KEEP_PREVIOUS:
        return current_bytes
    return current_bytes


def _payload_bytes(root: Path, files: dict[str, Any], kind: str) -> bytes | None:
    reference = files.get(kind)
    if reference is None:
        return None
    return file_bytes(root / reference.path)


def _relationships_for(
    snapshot: V2HoodSnapshot, source_run_id: str
) -> tuple[InventoryRelationship, ...]:
    items: list[InventoryRelationship] = []
    for relationship in snapshot.relationships:
        if relationship.source_run_id != source_run_id:
            continue
        target = relationship.target
        items.append(
            InventoryRelationship(
                relationship.kind,
                target.global_name or target.source_run_id or "",
                target.kind,
                relationship.required,
                target_owner=target.owner,
            )
        )
    return tuple(items)


def _text(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value
    return None
