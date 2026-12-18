"""Plan exact writes for owner-sharded hood publication."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from sase._git_remote import github_commit_url
from sase.agents_sync.bead_links import build_bead_page_links
from sase.agents_sync.inventory import ProjectHoodInventory
from sase.agents_sync.io import AgentsSyncFormatError, AgentsSyncRepositoryFormatError
from sase.agents_sync.links import hosted_provider
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.publication_validation import (
    load_validated_publication,
    previous_snapshot,
    snapshot_path,
)
from sase.agents_sync.publication_roster import (
    HoodRosterSummary,
    RosterSummaryKey,
    roster_summary_key,
)
from sase.agents_sync.rendering import (
    render_browsing_payload,
    render_targeted_browsing_payload,
)
from sase.agents_sync.v2_io import (
    check_manifest_write_size,
    check_snapshot_write_size,
    content_digest,
    owner_hood_directory_names,
    owner_manifest_path,
    read_hood_snapshot_bytes,
    read_owner_manifest,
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

_SnapshotKey = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class _CachedSnapshot:
    digest: str
    snapshot: V2HoodSnapshot


# Transaction-scoped reuse of already-validated unselected snapshots. The
# commit-drain transaction enables this around its per-hood publishes so
# several selected hoods share one validation/index load instead of
# re-reading every snapshot file per hood. Cleared on context exit and
# before retry prepares (upstream may have changed). No on-disk schema.
_TARGETED_CACHE_ENABLED = False
_TARGETED_SNAPSHOT_CACHE: dict[str, dict[_SnapshotKey, _CachedSnapshot]] = {}
_TARGETED_ROSTER_CACHE: dict[str, dict[RosterSummaryKey, HoodRosterSummary]] = {}


@contextmanager
def shared_targeted_planning() -> Iterator[None]:
    """Share validated snapshots across targeted plans in one transaction."""

    global _TARGETED_CACHE_ENABLED
    previous_enabled = _TARGETED_CACHE_ENABLED
    previous_cache = {
        key: dict(value) for key, value in _TARGETED_SNAPSHOT_CACHE.items()
    }
    previous_rosters = {
        key: dict(value) for key, value in _TARGETED_ROSTER_CACHE.items()
    }
    _TARGETED_CACHE_ENABLED = True
    _TARGETED_SNAPSHOT_CACHE.clear()
    _TARGETED_ROSTER_CACHE.clear()
    try:
        yield
    finally:
        _TARGETED_SNAPSHOT_CACHE.clear()
        _TARGETED_SNAPSHOT_CACHE.update(previous_cache)
        _TARGETED_ROSTER_CACHE.clear()
        _TARGETED_ROSTER_CACHE.update(previous_rosters)
        _TARGETED_CACHE_ENABLED = previous_enabled


def invalidate_shared_targeted_planning(repo_root: Path | None = None) -> None:
    """Drop cached snapshots so the next plan reloads from fresh upstream."""

    if repo_root is None:
        _TARGETED_SNAPSHOT_CACHE.clear()
        _TARGETED_ROSTER_CACHE.clear()
        return
    key = str(repo_root.resolve())
    _TARGETED_SNAPSHOT_CACHE.pop(key, None)
    _TARGETED_ROSTER_CACHE.pop(key, None)


def _targeted_cache_for(repo_root: Path) -> dict[_SnapshotKey, _CachedSnapshot] | None:
    if not _TARGETED_CACHE_ENABLED:
        return None
    key = str(repo_root.resolve())
    return _TARGETED_SNAPSHOT_CACHE.setdefault(key, {})


def _read_local_manifest_strict(
    repo_root: Path,
    owner: AgentOwnerIdentity,
    project: V2ProjectIdentity,
) -> tuple[V2OwnerManifest, tuple[str, ...]]:
    on_disk_hoods = owner_hood_directory_names(repo_root, owner)
    manifest_relative_path = owner_manifest_path(owner)
    if not (repo_root / manifest_relative_path).is_file() and on_disk_hoods:
        raise AgentsSyncRepositoryFormatError(
            f"owner manifest {manifest_relative_path!r} is missing but "
            f"{len(on_disk_hoods)} on-disk hood director"
            f"{'y' if len(on_disk_hoods) == 1 else 'ies'} exist; refusing to "
            "republish from an empty manifest"
        )
    try:
        previous_manifest = read_owner_manifest(repo_root, owner, project)
    except AgentsSyncRepositoryFormatError:
        raise
    except AgentsSyncFormatError as exc:
        raise AgentsSyncRepositoryFormatError(str(exc)) from exc
    entries = previous_manifest.by_hood()
    unreferenced_hoods = sorted(set(on_disk_hoods) - set(entries))
    if not unreferenced_hoods:
        return previous_manifest, ()
    return previous_manifest, (
        f"owner manifest {manifest_relative_path!r} omits "
        f"{len(unreferenced_hoods)} on-disk hood(s) "
        f"({', '.join(unreferenced_hoods)}); run "
        "`sase agent sync --repair-manifest` to restore them",
    )


def _check_local_manifest_write_size(
    hood_count: int,
    manifest_bytes: bytes,
) -> None:
    try:
        check_manifest_write_size(hood_count, manifest_bytes)
    except AgentsSyncRepositoryFormatError:
        raise
    except AgentsSyncFormatError as exc:
        raise AgentsSyncRepositoryFormatError(str(exc)) from exc


def _targeted_roster_cache_for(
    repo_root: Path,
) -> dict[RosterSummaryKey, HoodRosterSummary] | None:
    if not _TARGETED_CACHE_ENABLED:
        return None
    key = str(repo_root.resolve())
    return _TARGETED_ROSTER_CACHE.setdefault(key, {})


def plan_hoods(
    target: ProjectTarget,
    repo_root: Path,
    inventory: ProjectHoodInventory,
    hoods: tuple[str, ...],
    owner: AgentOwnerIdentity,
) -> tuple[dict[str, bytes], V2PublicationCounts]:
    project = V2ProjectIdentity(target.project_key, target.project)
    previous_manifest, manifest_diagnostics = _read_local_manifest_strict(
        repo_root, owner, project
    )
    entries = previous_manifest.by_hood()
    payload: dict[str, bytes] = {
        "schema.json": v2_json_bytes(v2_schema_document()),
        "agents/.gitkeep": b"",
        "families/.gitkeep": b"",
        "sessions/.gitkeep": b"",
    }
    current_snapshots: dict[tuple[str, str, str], V2HoodSnapshot] = {}
    published = refreshed = unchanged = sessions = runs = 0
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
    for hood in sorted(set(hoods)):
        previous = previous_snapshot(repo_root, owner, hood, entries.get(hood))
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
        # Owner-manifest writes always omit the per-hood file list; old
        # explicit lists on disk are still read and validated.
        entry = V2OwnerHoodEntry(
            content_digest(snapshot_bytes),
            None,
            len(hood_snapshot.runs),
            sum(is_session_container(item.kind) for item in hood_snapshot.containers),
        )
        existing = entries.get(hood)
        if existing is None:
            published += 1
        elif existing.digest == entry.digest:
            unchanged += 1
        else:
            refreshed += 1
        if existing is None or existing.digest != entry.digest:
            sessions += entry.agent_session_count
            runs += entry.run_count
        entries[hood] = entry
        payload.update(hood_payload)
        current_snapshots[(owner.username, owner.machine_name, hood)] = hood_snapshot

    manifest = V2OwnerManifest(owner, project, tuple(sorted(entries.items())))
    manifest_bytes = v2_json_bytes(manifest.to_json_dict())
    _check_local_manifest_write_size(len(manifest.hoods), manifest_bytes)
    payload[owner_manifest_path(owner)] = manifest_bytes
    manifests, snapshots, _summaries, diagnostics = load_validated_publication(
        repo_root,
        override_manifest=manifest,
        override_snapshots=current_snapshots,
        override_payload=payload,
    )
    bead_links, bead_diagnostics = build_bead_page_links(
        snapshots.values(),
        primary_root=target.primary_checkout,
        project=target.project,
    )
    payload.update(
        render_browsing_payload(
            manifests,
            snapshots,
            commit_url_base=_commit_url_base(inventory.primary_remote_url),
            commit_repo_name=inventory.primary_repo_name,
            bead_links=bead_links,
        )
    )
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
    )
    return payload, counts


def plan_targeted_hoods(
    target: ProjectTarget,
    repo_root: Path,
    inventory: ProjectHoodInventory,
    hoods: tuple[str, ...],
    owner: AgentOwnerIdentity,
    *,
    summary_cache_stats: dict[str, int] | None = None,
    summary_cache_path: Path | None = None,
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
    previous_manifest, manifest_diagnostics = _read_local_manifest_strict(
        repo_root, owner, project
    )
    entries = previous_manifest.by_hood()
    payload: dict[str, bytes] = {
        "schema.json": v2_json_bytes(v2_schema_document()),
        "agents/.gitkeep": b"",
        "families/.gitkeep": b"",
        "sessions/.gitkeep": b"",
    }
    cache = _targeted_cache_for(repo_root)
    roster_cache = _targeted_roster_cache_for(repo_root)
    current_snapshots: dict[tuple[str, str, str], V2HoodSnapshot] = {}
    published = refreshed = unchanged = sessions = runs = 0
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
        previous = _cached_previous_snapshot(repo_root, owner, hood, entry, cache)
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
        existing = entries.get(hood)
        if existing is None:
            published += 1
        elif existing.digest == entry_new.digest:
            unchanged += 1
        else:
            refreshed += 1
        if existing is None or existing.digest != entry_new.digest:
            sessions += entry_new.agent_session_count
            runs += entry_new.run_count
        entries[hood] = entry_new
        payload.update(hood_payload)
        key = (owner.username, owner.machine_name, hood)
        current_snapshots[key] = hood_snapshot

    manifest = V2OwnerManifest(owner, project, tuple(sorted(entries.items())))
    manifest_bytes = v2_json_bytes(manifest.to_json_dict())
    _check_local_manifest_write_size(len(manifest.hoods), manifest_bytes)
    payload[owner_manifest_path(owner)] = manifest_bytes
    base = (
        {
            key: item.snapshot
            for key, item in cache.items()
            if key not in current_snapshots
        }
        if cache is not None
        else None
    )
    base_digests = (
        {
            key: item.digest
            for key, item in cache.items()
            if key not in current_snapshots
        }
        if cache is not None
        else None
    )
    base_rosters = dict(roster_cache) if roster_cache is not None else None
    if base_rosters is not None:
        selected_identity = (owner.username, owner.machine_name)
        for roster_key in tuple(base_rosters):
            if roster_key[:2] == selected_identity and roster_key[4] in selected:
                base_rosters.pop(roster_key, None)
    validated_digests: dict[_SnapshotKey, str] | None = (
        {} if cache is not None else None
    )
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
    # Cache unselected snapshots and summaries only. Selected hoods are rebuilt
    # fresh on every plan (and applied by the caller), so retaining their new
    # bytes could serve unapplied state to a later plan.
    if cache is not None:
        assert validated_digests is not None
        for key in current_snapshots:
            cache.pop(key, None)
        cache.update(
            {
                key: _CachedSnapshot(validated_digests[key], value)
                for key, value in snapshots.items()
                if key not in current_snapshots
            }
        )
    if roster_cache is not None:
        selected_identity = (owner.username, owner.machine_name)
        for roster_key in tuple(roster_cache):
            if roster_key[:2] == selected_identity and roster_key[4] in selected:
                roster_cache.pop(roster_key, None)
        for manifest_item in manifests:
            for hood, entry in manifest_item.hoods:
                key = (
                    manifest_item.owner.username,
                    manifest_item.owner.machine_name,
                    hood,
                )
                if key not in current_snapshots:
                    roster_cache[
                        roster_summary_key(manifest_item, hood, entry.digest)
                    ] = summaries[key]
    selected_keys = frozenset(current_snapshots)
    # Bead links stay best-effort and scoped: only pages being written need
    # link resolution, so only selected snapshots are gathered.
    bead_links, bead_diagnostics = build_bead_page_links(
        tuple(snapshots[key] for key in sorted(selected_keys) if key in snapshots),
        primary_root=target.primary_checkout,
        project=target.project,
    )
    payload.update(
        render_targeted_browsing_payload(
            manifests,
            snapshots,
            summaries,
            selected_keys,
            commit_url_base=_commit_url_base(inventory.primary_remote_url),
            commit_repo_name=inventory.primary_repo_name,
            bead_links=bead_links,
        )
    )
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
    )
    return payload, counts


def _cached_previous_snapshot(
    repo_root: Path,
    owner: AgentOwnerIdentity,
    hood: str,
    entry: V2OwnerHoodEntry | None,
    cache: dict[tuple[str, str, str], _CachedSnapshot] | None,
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


def _commit_url_base(remote_url: str | None) -> str | None:
    if remote_url is None:
        return None
    sentinel_sha = "0" * 7
    commit_url = github_commit_url(
        remote_url,
        provider=hosted_provider(remote_url),
        sha=sentinel_sha,
    )
    if commit_url is None:
        return None
    return commit_url.removesuffix(f"/{sentinel_sha}")
