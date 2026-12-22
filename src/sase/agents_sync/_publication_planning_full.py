"""Plan complete owner-sharded hood publication payloads."""

from __future__ import annotations

from pathlib import Path

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync._publication_legacy_split import split_legacy_research_snapshot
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
from sase.agents_sync.io import AgentsSyncRepositoryFormatError
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.publication_validation import (
    load_validated_publication,
    previous_snapshot,
    snapshot_path,
)
from sase.agents_sync.rendering import render_browsing_payload
from sase.agents_sync.v2_io import (
    check_snapshot_write_size,
    content_digest,
    owner_manifest_path,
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


def plan_hoods(
    target: ProjectTarget,
    repo_root: Path,
    inventory: ProjectHoodInventory,
    hoods: tuple[str, ...],
    owner: AgentOwnerIdentity,
) -> tuple[dict[str, bytes], V2PublicationCounts]:
    project = V2ProjectIdentity(target.project_key, target.project)
    previous_manifest, manifest_diagnostics = read_local_manifest_strict(
        repo_root, owner, project
    )
    original_entries = previous_manifest.by_hood()
    refuse_omitted_research_root(repo_root, owner, original_entries)
    try:
        split = split_legacy_research_snapshot(
            repo_root,
            owner,
            project,
            original_entries,
            selected_hoods=None,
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
    current_snapshots: dict[tuple[str, str, str], V2HoodSnapshot] = {
        (owner.username, owner.machine_name, hood): snapshot
        for hood, snapshot in split.snapshots.items()
    }
    affected_hoods = set(split.affected_hoods)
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
    for hood in sorted(set(hoods)):
        previous: V2HoodSnapshot | None
        if hood in split.snapshots:
            previous = split.snapshots[hood]
        else:
            if snapshot_path(owner, hood) not in split.deleted_paths:
                refuse_omitted_snapshot(repo_root, owner, hood, entries)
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
        entries[hood] = entry
        payload.update(hood_payload)
        current_snapshots[(owner.username, owner.machine_name, hood)] = hood_snapshot
        affected_hoods.add(hood)

    try:
        manifest = V2OwnerManifest(owner, project, tuple(sorted(entries.items())))
        manifest_bytes = v2_json_bytes(manifest.to_json_dict())
        check_local_manifest_write_size(len(manifest.hoods), manifest_bytes)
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
                commit_url_base=commit_url_base(inventory.primary_remote_url),
                commit_repo_name=inventory.primary_repo_name,
                bead_links=bead_links,
            )
        )
        from sase.agents_sync.publication_promoted_roots import (
            plan_promoted_root_redirects,
        )

        promoted_stubs, promoted_deletions = plan_promoted_root_redirects(
            repo_root, snapshots, payload
        )
        payload.update(promoted_stubs)
        deleted_paths.extend(promoted_deletions)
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
