"""Plan publication payloads scoped to exactly the selected hoods."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync._publication_legacy_split import split_legacy_research_snapshot
from sase.agents_sync._publication_planning_cache import (
    CachedSnapshot,
    SnapshotKey,
    targeted_cache_for,
    targeted_roster_cache_for,
)
from sase.agents_sync._publication_planning_support import (
    check_local_manifest_write_size,
    commit_url_base,
    count_changed_snapshots,
    migration_repository_error,
    read_local_manifest_strict,
    refuse_omitted_research_root,
    refuse_omitted_snapshot,
)
from sase.agents_sync.bead_links import build_bead_page_links
from sase.agents_sync.inventory import ProjectHoodInventory
from sase.agents_sync.io import AgentsSyncFormatError, AgentsSyncRepositoryFormatError
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.publication_roster import roster_summary_key
from sase.agents_sync.publication_timing import DrainTiming
from sase.agents_sync.publication_validation import (
    load_validated_publication,
    previous_snapshot,
    snapshot_path,
)
from sase.agents_sync.rendering import render_targeted_browsing_payload
from sase.agents_sync.v2_io import (
    check_snapshot_write_size,
    content_digest,
    owner_manifest_path,
    read_hood_snapshot_bytes,
    v2_json_bytes,
    v2_schema_document,
)
from sase.agents_sync.v2_models import (
    V2HoodSnapshot,
    V2OwnerHoodEntry,
    V2OwnerManifest,
    V2ProjectIdentity,
    V2PublicationCounts,
    is_session_container,
)
from sase.core.agent_identity_facade import AgentOwnerIdentity


def plan_targeted_hoods(
    target: ProjectTarget,
    repo_root: Path,
    inventory: ProjectHoodInventory,
    hoods: tuple[str, ...],
    owner: AgentOwnerIdentity,
    *,
    summary_cache_stats: dict[str, int] | None = None,
    summary_cache_path: Path | None = None,
    drain_timing: DrainTiming | None = None,
) -> tuple[dict[str, bytes], V2PublicationCounts]:
    """Plan a targeted payload for exactly the selected hoods.

    The payload contains selected snapshots and run files, selected
    hood/agent/session/legacy pages, the changed owner manifest, and the
    affected root/user/machine indexes. Unrelated pages are omitted so the
    payload scales with the selection. Complete manifest entries are retained
    for every unselected hood and owner, and aggregate indexes keep complete
    totals and machine states.
    """
    selected = tuple(sorted(set(hoods)))
    if not selected:
        return {
            "schema.json": v2_json_bytes(v2_schema_document()),
            "agents/.gitkeep": b"",
            "families/.gitkeep": b"",
            "sessions/.gitkeep": b"",
        }, V2PublicationCounts()
    project = V2ProjectIdentity(target.project_key, target.project)
    previous_manifest, manifest_diagnostics = read_local_manifest_strict(
        repo_root, owner, project
    )
    original_entries = previous_manifest.by_hood()
    migration_selected = any(
        hood == "research" or hood.startswith("research.") for hood in selected
    )
    if migration_selected:
        refuse_omitted_research_root(repo_root, owner, original_entries)
    with _repository_stage(
        drain_timing,
        migration_selected and "research" in original_entries,
        "research_migration",
    ):
        try:
            split = split_legacy_research_snapshot(
                repo_root,
                owner,
                project,
                original_entries,
                selected_hoods=frozenset(selected),
            )
        except PublicationDrainTimedOut:
            raise
        except AgentsSyncRepositoryFormatError as exc:
            raise migration_repository_error(target, exc) from exc
    entries = split.entries
    payload: dict[str, bytes] = {
        "schema.json": v2_json_bytes(v2_schema_document()),
        "agents/.gitkeep": b"",
        "families/.gitkeep": b"",
        "sessions/.gitkeep": b"",
    }
    payload.update(split.payload)
    cache = targeted_cache_for(repo_root)
    roster_cache = targeted_roster_cache_for(repo_root)
    current_snapshots: dict[tuple[str, str, str], V2HoodSnapshot] = {
        (owner.username, owner.machine_name, hood): snapshot
        for hood, snapshot in split.snapshots.items()
    }
    affected_hoods = set(split.affected_hoods)
    cache_excluded_hoods = set(selected) | affected_hoods
    selected_snapshot_cache = (
        {
            key: item
            for key, item in cache.items()
            if key[:2] == (owner.username, owner.machine_name) and key[2] in selected
        }
        if cache is not None
        else None
    )
    _evict_shared_owner_cache(repo_root, owner, cache_excluded_hoods)
    deleted_paths = list(split.deleted_paths)
    withheld_runs: list[tuple[str, str]] = []
    withheld_hoods: list[tuple[str, str]] = []
    # Deferred so the protection and snapshot modules stay out of the TUI startup closure.
    from sase.agents_sync.publication_protection import PublicationProtectionScope
    from sase.agents_sync.publication_snapshot import (
        HoodWithheldError,
        build_hood_snapshot,
    )

    protection_scope = PublicationProtectionScope(
        project_key=target.project_key,
        repository_identity=target.remote_url,
    )
    protection_notes: list[str] = []
    for hood in selected:
        entry = entries.get(hood)
        previous: V2HoodSnapshot | None
        if hood in split.snapshots:
            previous = split.snapshots[hood]
        else:
            if snapshot_path(owner, hood) not in split.deleted_paths:
                refuse_omitted_snapshot(repo_root, owner, hood, entries)
            previous = _cached_previous_snapshot(
                repo_root, owner, hood, entry, selected_snapshot_cache
            )
            if previous is None:
                previous = previous_snapshot(repo_root, owner, hood, entry)
        try:
            hood_snapshot, hood_payload, hood_notes, hood_withheld = (
                build_hood_snapshot(
                    repo_root,
                    project,
                    owner,
                    hood,
                    inventory,
                    previous,
                    protection_scope=protection_scope,
                )
            )
        except HoodWithheldError as exc:
            protection_notes.append(
                f"withheld hood {exc.withheld.hood!r}: {exc.withheld.reason}"
            )
            withheld_runs.extend(exc.withheld.withheld_runs)
            withheld_hoods.append((exc.withheld.hood, exc.withheld.reason))
            continue
        protection_notes.extend(hood_notes)
        withheld_runs.extend(hood_withheld)
        hood_snapshot_path = snapshot_path(owner, hood)
        snapshot_bytes = v2_json_bytes(hood_snapshot.to_json_dict())
        check_snapshot_write_size(hood, snapshot_bytes)
        hood_payload[hood_snapshot_path] = snapshot_bytes
        entry_new = V2OwnerHoodEntry(
            content_digest(snapshot_bytes),
            None,
            len(hood_snapshot.runs),
            sum(is_session_container(item.kind) for item in hood_snapshot.containers),
        )
        entries[hood] = entry_new
        payload.update(hood_payload)
        key = (owner.username, owner.machine_name, hood)
        current_snapshots[key] = hood_snapshot
        affected_hoods.add(hood)

    try:
        with _repository_stage(
            drain_timing,
            bool(split.affected_hoods),
            "research_migration_manifest",
        ):
            manifest = V2OwnerManifest(owner, project, tuple(sorted(entries.items())))
            manifest_bytes = v2_json_bytes(manifest.to_json_dict())
            check_local_manifest_write_size(len(manifest.hoods), manifest_bytes)
            payload[owner_manifest_path(owner)] = manifest_bytes
    except PublicationDrainTimedOut:
        raise
    except Exception as exc:
        if split.affected_hoods:
            raise migration_repository_error(target, exc) from exc
        raise
    base = (
        {
            key: item.snapshot
            for key, item in cache.items()
            if key not in current_snapshots
            and not (
                key[:2] == (owner.username, owner.machine_name)
                and key[2] in cache_excluded_hoods
            )
        }
        if cache is not None
        else None
    )
    base_digests = (
        {
            key: item.digest
            for key, item in cache.items()
            if key not in current_snapshots
            and not (
                key[:2] == (owner.username, owner.machine_name)
                and key[2] in cache_excluded_hoods
            )
        }
        if cache is not None
        else None
    )
    base_rosters = dict(roster_cache) if roster_cache is not None else None
    if base_rosters is not None:
        for roster_key in tuple(base_rosters):
            if (
                roster_key[:2] == (owner.username, owner.machine_name)
                and roster_key[4] in cache_excluded_hoods
            ):
                base_rosters.pop(roster_key, None)
    validated_digests: dict[SnapshotKey, str] | None = {} if cache is not None else None
    try:
        with _repository_stage(
            drain_timing,
            bool(split.affected_hoods),
            "research_migration_validate_render",
        ):
            manifests, snapshots, summaries, diagnostics = load_validated_publication(
                repo_root,
                override_manifest=manifest,
                override_snapshots=current_snapshots,
                override_payload=payload,
                base_snapshots=base,
                summarize_unselected=True,
                base_summaries=base_rosters,
                summary_cache_stats=summary_cache_stats,
                summary_cache_path=summary_cache_path,
                base_snapshot_digests=base_digests,
                validated_digests=validated_digests,
            )
    except PublicationDrainTimedOut:
        raise
    except Exception as exc:
        if split.affected_hoods:
            raise migration_repository_error(target, exc) from exc
        raise
    # Cache unselected snapshots and summaries only. Selected hoods are rebuilt
    # fresh on every plan (and applied by the caller), so retaining their new
    # bytes could serve unapplied state to a later plan.
    if cache is not None:
        assert validated_digests is not None
        for key in current_snapshots:
            cache.pop(key, None)
        cache.update(
            {
                key: CachedSnapshot(validated_digests[key], value)
                for key, value in snapshots.items()
                if key not in current_snapshots
                and not (
                    key[:2] == (owner.username, owner.machine_name)
                    and key[2] in cache_excluded_hoods
                )
            }
        )
    if roster_cache is not None:
        for roster_key in tuple(roster_cache):
            if (
                roster_key[:2] == (owner.username, owner.machine_name)
                and roster_key[4] in cache_excluded_hoods
            ):
                roster_cache.pop(roster_key, None)
        for manifest_item in manifests:
            for hood, entry in manifest_item.hoods:
                key = (
                    manifest_item.owner.username,
                    manifest_item.owner.machine_name,
                    hood,
                )
                if key not in current_snapshots and not (
                    key[:2] == (owner.username, owner.machine_name)
                    and key[2] in cache_excluded_hoods
                ):
                    roster_cache[
                        roster_summary_key(manifest_item, hood, entry.digest)
                    ] = summaries[key]
    selected_keys = frozenset(current_snapshots)
    # Bead links stay best-effort and scoped: only pages being written need
    # link resolution, so only selected snapshots are gathered.
    try:
        with _repository_stage(
            drain_timing,
            bool(split.affected_hoods),
            "research_migration_validate_render",
        ):
            bead_links, bead_diagnostics = build_bead_page_links(
                tuple(
                    snapshots[key] for key in sorted(selected_keys) if key in snapshots
                ),
                primary_root=target.primary_checkout,
                project=target.project,
            )
            payload.update(
                render_targeted_browsing_payload(
                    manifests,
                    snapshots,
                    summaries,
                    selected_keys,
                    commit_url_base=commit_url_base(inventory.primary_remote_url),
                    commit_repo_name=inventory.primary_repo_name,
                    bead_links=bead_links,
                )
            )
            from sase.agents_sync.publication_promoted_roots import (
                plan_promoted_root_redirects as _plan_promoted_root_redirects,
            )

            _selected_snapshots = {
                key: snapshots[key] for key in sorted(selected_keys) if key in snapshots
            }
            _promoted_stubs, _promoted_deletions = _plan_promoted_root_redirects(
                repo_root, _selected_snapshots, payload
            )
            payload.update(_promoted_stubs)
            deleted_paths.extend(_promoted_deletions)
    except PublicationDrainTimedOut:
        raise
    except Exception as exc:
        if split.affected_hoods:
            raise migration_repository_error(target, exc) from exc
        raise
    try:
        with _repository_stage(
            drain_timing,
            bool(split.affected_hoods),
            "research_migration_count",
        ):
            published, refreshed, unchanged, sessions, runs = count_changed_snapshots(
                affected_hoods, current_snapshots, original_entries
            )
    except PublicationDrainTimedOut:
        raise
    except Exception as exc:
        if split.affected_hoods:
            raise migration_repository_error(target, exc) from exc
        raise
    deleted_paths = [path for path in deleted_paths if path not in payload]
    counts = V2PublicationCounts(
        hoods_published=published,
        hoods_refreshed=refreshed,
        hoods_unchanged=unchanged,
        agent_sessions_published=sessions,
        runs_published=runs,
        diagnostics=tuple(
            dict.fromkeys(
                (
                    *manifest_diagnostics,
                    *inventory.diagnostics,
                    *diagnostics,
                    *bead_diagnostics,
                    *protection_notes,
                )
            )
        ),
        withheld_runs=tuple(dict.fromkeys(withheld_runs)),
        withheld_hoods=tuple(dict.fromkeys(withheld_hoods)),
        deleted_paths=tuple(deleted_paths),
        legacy_migrated=bool(split.affected_hoods),
    )
    return payload, counts


def _evict_shared_owner_cache(
    repo_root: Path,
    owner: AgentOwnerIdentity,
    hoods: set[str],
) -> None:
    identity = (owner.username, owner.machine_name)
    snapshots = targeted_cache_for(repo_root)
    if snapshots is not None:
        for snapshot_key in tuple(snapshots):
            if snapshot_key[:2] == identity and snapshot_key[2] in hoods:
                snapshots.pop(snapshot_key, None)
    rosters = targeted_roster_cache_for(repo_root)
    if rosters is not None:
        for roster_key in tuple(rosters):
            if roster_key[:2] == identity and roster_key[4] in hoods:
                rosters.pop(roster_key, None)


def _cached_previous_snapshot(
    repo_root: Path,
    owner: AgentOwnerIdentity,
    hood: str,
    entry: V2OwnerHoodEntry | None,
    cache: dict[tuple[str, str, str], CachedSnapshot] | None,
) -> V2HoodSnapshot | None:
    if cache is None or entry is None:
        return None
    key = (owner.username, owner.machine_name, hood)
    cached = cache.get(key)
    if cached is None:
        return None
    if cached.snapshot.owner != owner or cached.snapshot.local_hood != hood:
        return None
    if cached.digest != entry.digest:
        return None
    relative = snapshot_path(owner, hood)
    raw = read_hood_snapshot_bytes(repo_root / relative, label=relative)
    if content_digest(raw) != entry.digest:
        raise AgentsSyncFormatError(
            f"existing snapshot digest mismatch for hood {hood!r}"
        )
    return cached.snapshot


@contextmanager
def _repository_stage(
    timer: DrainTiming | None,
    enabled: bool,
    name: str,
) -> Iterator[None]:
    """Time shared migration work without changing selected-hood attribution."""

    if timer is None or not enabled:
        yield
        return
    previous_stage = timer.stage
    try:
        with timer.record_stage(name):
            yield
    finally:
        # DrainTiming.record_stage accumulates duration but intentionally keeps
        # the last stage name; selected-only work must restore its hood stage.
        timer.stage = previous_stage
