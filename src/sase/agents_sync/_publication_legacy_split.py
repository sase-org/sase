"""Losslessly partition a persisted legacy research hood into swarm shards."""

from __future__ import annotations

from dataclasses import dataclass, replace
import os
from pathlib import Path

from sase.agents_sync.io import AgentsSyncFormatError, AgentsSyncRepositoryFormatError
from sase.agents_sync.publication_hoods import (
    PUBLICATION_SHARDED_HOOD_ROOTS,
    in_publication_hood,
    publication_hood,
    sharded_hood_root,
)
from sase.agents_sync.publication_validation import (
    check_explicit_file_set,
    previous_snapshot,
    snapshot_path,
    verify_run_files,
)
from sase.agents_sync.v2_io import (
    check_snapshot_write_size,
    content_digest,
    v2_json_bytes,
    validate_snapshot,
)
from sase.agents_sync.v2_models import (
    V2ContainerRecord,
    V2HoodSnapshot,
    V2OwnerHoodEntry,
    V2ProjectIdentity,
    V2RelationshipRecord,
    V2RelationshipTarget,
    V2RunRecord,
    canonical_container_kind,
    is_session_container,
)
from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    AgentOwnerIdentity,
    agent_name_ancestors,
    globalize_agent_name,
)

_LOCAL_IDENTITY = AgentIdentitySnapshot.unconfigured()


@dataclass(frozen=True, slots=True)
class _LegacyResearchSplit:
    entries: dict[str, V2OwnerHoodEntry]
    snapshots: dict[str, V2HoodSnapshot]
    payload: dict[str, bytes]
    affected_hoods: frozenset[str]
    deleted_paths: tuple[str, ...]


def split_legacy_research_snapshot(
    repo_root: Path,
    owner: AgentOwnerIdentity,
    project: V2ProjectIdentity,
    entries: dict[str, V2OwnerHoodEntry],
    *,
    selected_hoods: frozenset[str] | None,
) -> _LegacyResearchSplit:
    """Split the owner's legacy research root when this pass may touch it.

    ``selected_hoods=None`` means full reconciliation. Targeted passes migrate
    only when a research root or child was selected.
    """

    original = dict(entries)
    root = sorted(PUBLICATION_SHARDED_HOOD_ROOTS)[0]
    root_entry = original.get(root)
    if root_entry is None:
        return _LegacyResearchSplit(original, {}, {}, frozenset(), ())
    if selected_hoods is not None and not any(
        sharded_hood_root(hood) == root for hood in selected_hoods
    ):
        return _LegacyResearchSplit(original, {}, {}, frozenset(), ())

    try:
        legacy = previous_snapshot(repo_root, owner, root, root_entry)
        assert legacy is not None
        if legacy.project != project:
            raise AgentsSyncFormatError(
                f"legacy snapshot {snapshot_path(owner, root)!r} belongs to another project"
            )
        if root_entry.files is not None:
            check_explicit_file_set(
                legacy, root_entry, (owner.username, owner.machine_name, root)
            )
        groups = _partition_legacy(legacy)
        # A root that contains only bare/fallback runs is already in its final
        # partition. Targeted child work need not read or verify those runs.
        if not any(hood != root for hood in groups):
            return _LegacyResearchSplit(original, {}, {}, frozenset(), ())
        for run in legacy.runs:
            verify_run_files(repo_root, run)

        split_snapshots = _split_snapshot(legacy, owner, project, groups)
        merged: dict[str, V2HoodSnapshot] = {}
        for hood, partition in split_snapshots.items():
            # The legacy root is the source being partitioned; merging its
            # full contents back into the root partition would duplicate the
            # child runs that have just moved to shards.
            if hood == root:
                merged[hood] = partition
                continue
            existing_entry = original.get(hood)
            existing_path = repo_root / snapshot_path(owner, hood)
            if existing_entry is None:
                if _has_existing_or_aliased_destination(repo_root, existing_path):
                    raise AgentsSyncFormatError(
                        f"legacy split destination {str(existing_path)!r} is absent from "
                        "the owner manifest; run `sase agent sync --repair-manifest`"
                    )
                merged[hood] = partition
                continue
            destination = previous_snapshot(repo_root, owner, hood, existing_entry)
            assert destination is not None
            if destination.project != project:
                raise AgentsSyncFormatError(
                    f"existing shard {snapshot_path(owner, hood)!r} belongs to another project"
                )
            if existing_entry.files is not None:
                check_explicit_file_set(
                    destination,
                    existing_entry,
                    (owner.username, owner.machine_name, hood),
                )
            for run in destination.runs:
                if not in_publication_hood(run.local_name, hood, _LOCAL_IDENTITY):
                    raise AgentsSyncFormatError(
                        f"existing shard {hood!r} contains a run routed to another hood"
                    )
                verify_run_files(repo_root, run)
            merged[hood] = _merge_shards(partition, destination, owner, project, hood)

        all_snapshots = dict(merged)
        _rewrite_cross_shard_edges(all_snapshots, owner)
        ownership_snapshots = dict(all_snapshots)
        affected = set(all_snapshots) | {root}
        for hood, entry in original.items():
            if hood in affected:
                continue
            retained = previous_snapshot(repo_root, owner, hood, entry)
            assert retained is not None
            if retained.project != project:
                raise AgentsSyncFormatError(
                    f"retained snapshot {snapshot_path(owner, hood)!r} belongs to "
                    "another project"
                )
            if entry.files is not None:
                check_explicit_file_set(
                    retained,
                    entry,
                    (owner.username, owner.machine_name, hood),
                )
            ownership_snapshots[hood] = retained
        _validate_output_ownership(ownership_snapshots)
        payload: dict[str, bytes] = {}
        final_entries = dict(original)
        final_entries.pop(root, None)
        for hood, snapshot in sorted(all_snapshots.items()):
            validate_snapshot(snapshot)
            encoded = v2_json_bytes(snapshot.to_json_dict())
            check_snapshot_write_size(hood, encoded)
            payload[snapshot_path(owner, hood)] = encoded
            final_entries[hood] = V2OwnerHoodEntry(
                content_digest(encoded),
                None,
                len(snapshot.runs),
                sum(is_session_container(row.kind) for row in snapshot.containers),
            )
        deleted: tuple[str, ...] = ()
        if root not in all_snapshots:
            root_dir = repo_root / snapshot_path(owner, root)
            deleted = (
                f"{root_dir.parent.relative_to(repo_root).as_posix()}/snapshot.json",
                f"{root_dir.parent.relative_to(repo_root).as_posix()}/README.md",
            )
        return _LegacyResearchSplit(
            final_entries,
            all_snapshots,
            payload,
            frozenset(all_snapshots) | frozenset({root}),
            deleted,
        )
    except AgentsSyncRepositoryFormatError:
        raise
    except AgentsSyncFormatError as exc:
        raise AgentsSyncRepositoryFormatError(
            f"legacy research split failed for {owner.username}.{owner.machine_name}: {exc}"
        ) from exc


def _has_existing_or_aliased_destination(repo_root: Path, path: Path) -> bool:
    """Treat dangling symlinks and symlinked parents as existing authorities."""

    readme = path.parent / "README.md"
    for candidate in (path, readme):
        cursor = repo_root
        for part in candidate.relative_to(repo_root).parts:
            cursor = cursor / part
            if cursor.is_symlink():
                return True
        if os.path.lexists(candidate):
            return True
    return False


def _partition_legacy(snapshot: V2HoodSnapshot) -> dict[str, tuple[V2RunRecord, ...]]:
    groups: dict[str, list[V2RunRecord]] = {}
    for run in snapshot.runs:
        hood = publication_hood(run.local_name, _LOCAL_IDENTITY)
        groups.setdefault(hood, []).append(run)
    return {
        hood: tuple(sorted(runs, key=lambda run: run.source_run_id))
        for hood, runs in groups.items()
    }


def _split_snapshot(
    snapshot: V2HoodSnapshot,
    owner: AgentOwnerIdentity,
    project: V2ProjectIdentity,
    runs_by_hood: dict[str, tuple[V2RunRecord, ...]],
) -> dict[str, V2HoodSnapshot]:
    run_hood = {
        run.source_run_id: hood for hood, runs in runs_by_hood.items() for run in runs
    }
    containers_by_hood: dict[str, list[V2ContainerRecord]] = {
        hood: [] for hood in runs_by_hood
    }
    for container in snapshot.containers:
        members_by_hood: dict[str, list[str]] = {}
        for member in container.member_source_run_ids:
            hood = run_hood.get(member)
            if hood is None:
                raise AgentsSyncFormatError(
                    f"legacy container {container.global_name!r} references a missing run"
                )
            members_by_hood.setdefault(hood, []).append(member)
        if is_session_container(container.kind) and len(members_by_hood) > 1:
            raise AgentsSyncFormatError(
                f"agent session {container.global_name!r} spans research shards"
            )
        for hood, members in members_by_hood.items():
            containers_by_hood[hood].append(
                replace(
                    container,
                    member_source_run_ids=tuple(sorted(members)),
                )
            )

    relationships_by_hood: dict[str, list[V2RelationshipRecord]] = {
        hood: [] for hood in runs_by_hood
    }
    global_by_id = {
        run.source_run_id: run.global_name
        for runs in runs_by_hood.values()
        for run in runs
    }
    global_home = {
        run.global_name: hood for hood, runs in runs_by_hood.items() for run in runs
    }
    for relationship in snapshot.relationships:
        hood = run_hood.get(relationship.source_run_id)
        if hood is None:
            raise AgentsSyncFormatError("legacy relationship source is missing")
        target = relationship.target
        required = relationship.required
        target_source_id = target.source_run_id
        target_hood = (
            run_hood.get(target_source_id)
            if target.kind == "source_run_id" and target_source_id is not None
            else None
        )
        if target_hood is not None and target_hood != hood:
            assert target_source_id is not None
            target = V2RelationshipTarget(
                "global_name",
                global_name=global_by_id[target_source_id],
                owner=owner,
            )
            required = False
        elif (
            target.kind == "global_name"
            and target.global_name in global_home
            and global_home[target.global_name] != hood
        ):
            target = V2RelationshipTarget(
                "global_name", global_name=target.global_name, owner=owner
            )
            required = False
        relationships_by_hood[hood].append(
            replace(relationship, target=target, required=required)
        )

    result: dict[str, V2HoodSnapshot] = {}
    for hood, runs in runs_by_hood.items():
        ancestors = tuple(
            sorted(
                {
                    globalize_agent_name(ancestor, owner)
                    for run in runs
                    for ancestor in agent_name_ancestors(
                        run.local_name, _LOCAL_IDENTITY
                    )
                }
            )
        )
        result[hood] = V2HoodSnapshot(
            owner,
            project,
            hood,
            globalize_agent_name(hood, owner),
            ancestors,
            runs,
            tuple(
                sorted(
                    containers_by_hood[hood],
                    key=lambda item: (item.kind, item.global_name),
                )
            ),
            tuple(relationships_by_hood[hood]),
        )
    return result


def _merge_shards(
    left: V2HoodSnapshot,
    right: V2HoodSnapshot,
    owner: AgentOwnerIdentity,
    project: V2ProjectIdentity,
    hood: str,
) -> V2HoodSnapshot:
    if (
        left.project != right.project
        or left.local_hood != hood
        or right.local_hood != hood
    ):
        raise AgentsSyncFormatError(
            f"incompatible snapshots for research shard {hood!r}"
        )
    runs_by_id: dict[str, V2RunRecord] = {}
    global_to_id: dict[str, str] = {}
    for run in (*left.runs, *right.runs):
        prior_run = runs_by_id.get(run.source_run_id)
        if prior_run is not None and prior_run != run:
            raise AgentsSyncFormatError(
                f"conflicting duplicate run {run.source_run_id!r} in shard {hood!r}"
            )
        prior_id = global_to_id.get(run.global_name)
        if prior_id is not None and prior_id != run.source_run_id:
            raise AgentsSyncFormatError(
                f"conflicting run identity {run.global_name!r} in shard {hood!r}"
            )
        runs_by_id[run.source_run_id] = run
        global_to_id[run.global_name] = run.source_run_id

    containers: dict[tuple[str, str], V2ContainerRecord] = {}
    kind_by_name: dict[str, str] = {}
    for container in (*left.containers, *right.containers):
        kind = canonical_container_kind(container.kind)
        if kind == "clan" and container.commits:
            raise AgentsSyncFormatError(
                f"clan container {container.global_name!r} has session commits"
            )
        prior_kind = kind_by_name.get(container.global_name)
        if prior_kind is not None and prior_kind != kind:
            raise AgentsSyncFormatError(
                f"conflicting container kinds for {container.global_name!r}"
            )
        kind_by_name[container.global_name] = kind
        key = (kind, container.global_name)
        prior_container = containers.get(key)
        if prior_container is None:
            containers[key] = replace(container, kind=kind)
            continue
        members = tuple(
            sorted(
                set(prior_container.member_source_run_ids)
                | set(container.member_source_run_ids)
            )
        )
        commits = _merge_commits(
            prior_container.commits, container.commits, container.global_name
        )
        containers[key] = replace(
            prior_container, member_source_run_ids=members, commits=commits
        )

    relationships = _merge_relationships(left.relationships, right.relationships, hood)
    runs = tuple(sorted(runs_by_id.values(), key=lambda item: item.source_run_id))
    ancestors = tuple(
        sorted(set(left.structural_ancestors) | set(right.structural_ancestors))
    )
    return V2HoodSnapshot(
        owner,
        project,
        hood,
        globalize_agent_name(hood, owner),
        ancestors,
        runs,
        tuple(
            sorted(containers.values(), key=lambda item: (item.kind, item.global_name))
        ),
        relationships,
    )


def _merge_commits(left: tuple, right: tuple, container_name: str) -> tuple:
    by_sha = {commit.sha: commit for commit in left}
    for commit in right:
        previous = by_sha.get(commit.sha)
        if previous is not None and previous != commit:
            raise AgentsSyncFormatError(
                f"conflicting commit {commit.sha!r} for container {container_name!r}"
            )
        by_sha[commit.sha] = commit
    return tuple(
        sorted(by_sha.values(), key=lambda item: (item.committed_at, item.sha))
    )


def _merge_relationships(
    left: tuple[V2RelationshipRecord, ...],
    right: tuple[V2RelationshipRecord, ...],
    hood: str,
) -> tuple[V2RelationshipRecord, ...]:
    by_source_kind: dict[tuple[str, str], list[V2RelationshipRecord]] = {}
    rows: dict[tuple[object, ...], V2RelationshipRecord] = {}
    for relation in (*left, *right):
        target = relation.target
        key = (
            relation.kind,
            relation.source_run_id,
            target.kind,
            target.source_run_id,
            target.global_name,
        )
        prior = rows.get(key)
        if prior is not None and prior != relation:
            raise AgentsSyncFormatError(
                f"conflicting duplicate relationship in shard {hood!r}"
            )
        rows[key] = relation
        by_source_kind.setdefault((relation.source_run_id, relation.kind), []).append(
            relation
        )
    for (source, kind), relations in by_source_kind.items():
        targets = {
            (item.target.kind, item.target.source_run_id, item.target.global_name)
            for item in relations
        }
        if kind != "wait" and len(targets) > 1:
            raise AgentsSyncFormatError(
                f"competing {kind!r} relationships for {source!r} in shard {hood!r}"
            )
    return tuple(
        sorted(
            rows.values(),
            key=lambda item: (
                item.kind,
                item.source_run_id,
                item.target.kind,
                item.target.source_run_id or item.target.global_name or "",
            ),
        )
    )


def _rewrite_cross_shard_edges(
    snapshots: dict[str, V2HoodSnapshot], owner: AgentOwnerIdentity
) -> None:
    run_home = {
        run.source_run_id: hood
        for hood, snapshot in snapshots.items()
        for run in snapshot.runs
    }
    run_global = {
        run.source_run_id: run.global_name
        for snapshot in snapshots.values()
        for run in snapshot.runs
    }
    global_home = {
        run.global_name: hood
        for hood, snapshot in snapshots.items()
        for run in snapshot.runs
    }
    for hood, snapshot in tuple(snapshots.items()):
        relationships: list[V2RelationshipRecord] = []
        for relation in snapshot.relationships:
            target = relation.target
            target_source_id = target.source_run_id
            target_hood = (
                run_home.get(target_source_id)
                if target.kind == "source_run_id" and target_source_id is not None
                else None
            )
            if target_hood is not None and target_hood != hood:
                assert target_source_id is not None
                relation = replace(
                    relation,
                    target=V2RelationshipTarget(
                        "global_name",
                        global_name=run_global[target_source_id],
                        owner=owner,
                    ),
                    required=False,
                )
            elif (
                target.kind == "global_name"
                and target.global_name in global_home
                and global_home[target.global_name] != hood
            ):
                relation = replace(
                    relation,
                    target=V2RelationshipTarget(
                        "global_name", global_name=target.global_name, owner=owner
                    ),
                    required=False,
                )
            relationships.append(relation)
        snapshots[hood] = replace(snapshot, relationships=tuple(relationships))


def _validate_output_ownership(
    snapshots: dict[str, V2HoodSnapshot],
) -> None:
    run_names: dict[str, tuple[str, str]] = {}
    source_ids: dict[str, tuple[str, str]] = {}
    session_pages: dict[str, str] = {}
    file_owners: dict[str, str] = {}
    for hood, snapshot in snapshots.items():
        for run in snapshot.runs:
            previous = run_names.get(run.global_name)
            if previous is not None and previous[0] != hood:
                raise AgentsSyncFormatError(
                    f"run page {run.global_name!r} is assigned to multiple research shards"
                )
            run_names[run.global_name] = (hood, run.source_run_id)
            previous_id = source_ids.get(run.source_run_id)
            if previous_id is not None and previous_id[0] != hood:
                raise AgentsSyncFormatError(
                    f"source run {run.source_run_id!r} is assigned to multiple shards"
                )
            source_ids[run.source_run_id] = (hood, run.global_name)
            for _kind, reference in run.files:
                previous_owner = file_owners.get(reference.path)
                if previous_owner is not None and previous_owner != run.source_run_id:
                    raise AgentsSyncFormatError(
                        f"file path {reference.path!r} has ambiguous run ownership"
                    )
                file_owners[reference.path] = run.source_run_id
        for container in snapshot.containers:
            if not is_session_container(container.kind):
                continue
            previous_hood = session_pages.get(container.global_name)
            if previous_hood is not None and previous_hood != hood:
                raise AgentsSyncFormatError(
                    f"agent session page {container.global_name!r} has multiple destinations"
                )
            session_pages[container.global_name] = hood
