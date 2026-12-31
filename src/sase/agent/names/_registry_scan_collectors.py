"""Top-level source collectors for the durable agent-name registry."""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
import os
from pathlib import Path
from stat import S_ISDIR
from typing import Any

from sase.agent.names._registry_entries import (
    CARRIED_RESERVATION_KINDS,
    local_entry_provenance,
    owner_namespace_entry,
)
from sase.agent.names._registry_scan_entries import (
    promote_container_over_auto_prefix,
    add_owner_clan,
    add_owner_agent_session,
    add_owner_names,
    entry_is_covered,
    localize_payload_name,
    source_owner_from_payload,
)
from sase.agent.names._registry_scan_payloads import (
    artifact_owner,
    bundle_owner,
    clan_from_payload,
    agent_session_from_payload,
    load_dismissed_suffixes,
    owner_identity_names,
    read_present_json_object,
    stat_present,
)
from sase.agent.names._registry_sources import (
    ArtifactSource,
    BundleSource,
    NameSources,
)
from sase.core.agent_artifact_paths import iter_agent_artifact_dirs
from sase.core.agent_identity_facade import AgentIdentitySnapshot
from sase.core.paths import sase_projects_dir, sase_subdir


def collect_planned_reservation_entries(
    entries: dict[str, dict[str, Any]],
    existing: dict[str, Any] | None,
    identity: AgentIdentitySnapshot | None = None,
) -> None:
    if existing is None:
        return
    existing_entries = existing.get("entries")
    if not isinstance(existing_entries, dict):
        return
    for name, entry in existing_entries.items():
        if not isinstance(name, str) or not isinstance(entry, dict):
            continue
        if entry.get("reservation_kind") not in CARRIED_RESERVATION_KINDS:
            continue
        retained = dict(entry)
        if retained.get("origin") in {None, "local"} and identity is not None:
            retained.update(local_entry_provenance(name, identity))
        entries[name] = retained


def collect_inflight_claim_entries(
    entries: dict[str, dict[str, Any]],
    existing: dict[str, Any] | None,
    identity: AgentIdentitySnapshot,
) -> None:
    """Keep live local claims the unlocked scan could not yet identify.

    A runner reserves its name before it writes the named metadata that the
    ordinary artifact scan consumes.  Rechecking only absent existing entries
    while holding the allocation lock closes that interval without adding I/O
    to the usual fully-derived rebuild path.
    """
    if existing is None:
        return
    existing_entries = existing.get("entries")
    if not isinstance(existing_entries, dict):
        return

    dismissed_suffixes: set[str] | None = None
    for name, entry in existing_entries.items():
        if name in entries or not isinstance(name, str) or not isinstance(entry, dict):
            continue
        if not _is_local_inflight_claim(entry):
            continue
        artifact_dir = entry.get("artifacts_dir")
        if not isinstance(artifact_dir, str) or not artifact_dir:
            continue
        artifact_path = Path(artifact_dir).expanduser()
        try:
            if not _is_present_dir(artifact_path):
                continue
            meta = read_present_json_object(artifact_path / "agent_meta.json")
            done = read_present_json_object(artifact_path / "done.json")
        except OSError:
            # An unreadable owner cannot be disproved, so its name stays taken.
            entries[name] = dict(entry)
            continue
        if payload_has_identity(meta, done):
            context = _artifact_directory_context(artifact_path)
            if context is None:
                continue
            project_dir, workflow_dir = context
            if dismissed_suffixes is None:
                dismissed_suffixes = load_dismissed_suffixes()
            derived: dict[str, dict[str, Any]] = {}
            add_artifact_entries(
                derived,
                ArtifactSource(
                    project_dir.name,
                    workflow_dir.name,
                    str(artifact_path),
                    meta,
                    done,
                ),
                dismissed_suffixes,
                identity,
            )
            for derived_name, derived_entry in derived.items():
                entries.setdefault(derived_name, derived_entry)
            continue

        if done is None and meta is not None:
            # Keep this import local: _common imports name lookup helpers.
            from sase.agent.names._common import is_process_alive

            if is_process_alive(meta, artifact_path):
                entries[name] = dict(entry)


def _is_local_inflight_claim(entry: dict[str, Any]) -> bool:
    return (
        entry.get("origin") in {None, "local"}
        and entry.get("source") == "artifact"
        and entry.get("reservation_kind")
        not in CARRIED_RESERVATION_KINDS | {"auto_prefix", "owner_namespace"}
    )


def _is_present_dir(path: Path) -> bool:
    """Return whether *path* is a directory, raising when it cannot be told."""
    stat = stat_present(path)
    return stat is not None and S_ISDIR(stat.st_mode)


def payload_has_identity(
    meta: dict[str, Any] | None,
    done: dict[str, Any] | None,
) -> bool:
    return bool(
        owner_identity_names(meta, done)
        or clan_from_payload(meta)
        or agent_session_from_payload(meta)
    )


def _artifact_directory_context(artifact_dir: Path) -> tuple[Path, Path] | None:
    """Return the project and workflow parents for a legacy or sharded artifact."""
    for workflow_dir in artifact_dir.parents:
        artifacts_root = workflow_dir.parent
        if artifacts_root.name == "artifacts":
            return artifacts_root.parent, workflow_dir
    return None


def collect_artifact_entries(
    entries: dict[str, dict[str, Any]],
    identity: AgentIdentitySnapshot,
    sources: NameSources,
) -> None:
    """Derive the entries of every scanned artifact directory."""
    for source in sources.artifacts:
        add_artifact_entries(entries, source, sources.dismissed_suffixes, identity)


def add_artifact_entries(
    entries: dict[str, dict[str, Any]],
    source: ArtifactSource,
    dismissed_suffixes: Collection[str],
    identity: AgentIdentitySnapshot,
) -> None:
    """Derive all registry entries owned by one artifact directory."""
    meta, done = source.meta, source.done
    if meta is None and done is None:
        return
    state = "done" if done is not None else "active"
    if os.path.basename(source.path) in dismissed_suffixes:
        state = "dismissed"
    owner = artifact_owner(
        project_name=source.project_name,
        workflow_name=source.workflow_name,
        artifact_dir=source.path,
        state=state,
    )
    provenance_payload = meta or done or {}
    clan = clan_from_payload(meta)
    agent_session = agent_session_from_payload(meta)
    names = owner_identity_names(meta, done)
    add_owner_clan(
        entries,
        _localize_clan(clan, provenance_payload, identity),
        owner,
        provenance_payload,
        identity,
    )
    add_owner_agent_session(
        entries,
        _localize_optional_name(agent_session, provenance_payload, identity),
        owner,
        provenance_payload,
        identity,
    )
    add_owner_names(
        entries,
        _localize_names(names, provenance_payload, identity),
        owner,
        provenance_payload,
        identity,
    )


def collect_dismissed_bundle_entries(
    entries: dict[str, dict[str, Any]],
    identity: AgentIdentitySnapshot,
    sources: NameSources,
) -> None:
    """Derive the entries of every scanned dismissed bundle."""
    for bundle in sources.bundles:
        collect_single_bundle_entries(entries, bundle, identity)


def collect_single_bundle_entries(
    entries: dict[str, dict[str, Any]],
    source: BundleSource,
    identity: AgentIdentitySnapshot,
) -> None:
    """Derive all registry entries owned by one dismissed bundle."""
    bundle = source.payload
    owner = bundle_owner(source.path, bundle)
    clan = clan_from_payload(bundle)
    agent_session = agent_session_from_payload(bundle)
    names = owner_identity_names(bundle, bundle=True)
    add_owner_clan(
        entries,
        _localize_clan(clan, bundle, identity),
        owner,
        bundle,
        identity,
    )
    add_owner_agent_session(
        entries,
        _localize_optional_name(agent_session, bundle, identity),
        owner,
        bundle,
        identity,
    )
    add_owner_names(
        entries,
        _localize_names(names, bundle, identity),
        owner,
        bundle,
        identity,
    )


# File times come from a coarser clock than the one a scan is dated with.
_CLOCK_SLACK_NS = 2 * 1_000_000_000


def later_sources_are_covered(
    entries: Mapping[str, Any],
    identity: AgentIdentitySnapshot,
    *,
    scanned_at_ns: int,
) -> bool:
    """Return whether *entries* already hold every owner that appeared since.

    Running agents rewrite their files all the time, mostly without changing a
    name. This parses only the files that changed after the scan began, so it
    may run under the name lock. A deleted owner is not noticed here; its name
    just stays reserved until a later proof finds the owner missing.
    """
    later: dict[str, dict[str, Any]] = {}
    try:
        collect_changed_source_entries(later, identity, scanned_at_ns=scanned_at_ns)
    except OSError:
        return False
    return all(
        entry_is_covered(entries.get(name), entry) for name, entry in later.items()
    )


def collect_changed_source_entries(
    entries: dict[str, dict[str, Any]],
    identity: AgentIdentitySnapshot,
    *,
    scanned_at_ns: int,
) -> None:
    """Derive entries only from sources that may have changed since a scan began.

    Every source is still stat'ed, but an unchanged one is never parsed, so
    this stays cheap on an archive of any size.

    Raises:
        OSError: If a source could not be read. It may hold any name.
    """
    since_ns = scanned_at_ns - _CLOCK_SLACK_NS
    projects_dir = sase_projects_dir()
    for project_dir in _child_dirs(projects_dir):
        for workflow_dir in _child_dirs(project_dir / "artifacts"):
            for artifact_dir in iter_agent_artifact_dirs(
                project_dir.name,
                workflow_dir.name,
                projects_root=projects_dir,
            ):
                directory = str(artifact_dir)
                files = (f"{directory}/agent_meta.json", f"{directory}/done.json")
                if not any(
                    _path_changed_since(path, since_ns) for path in (directory, *files)
                ):
                    continue
                meta, done = (read_present_json_object(Path(path)) for path in files)
                add_artifact_entries(
                    entries,
                    ArtifactSource(
                        project_dir.name, workflow_dir.name, directory, meta, done
                    ),
                    # Dismissal sets only an entry's state, never its names.
                    (),
                    identity,
                )
    for path in _changed_bundle_files(sase_subdir("dismissed_bundles"), since_ns):
        payload = read_present_json_object(path)
        if payload is not None:
            collect_single_bundle_entries(
                entries, BundleSource(str(path), payload), identity
            )
    collect_owner_namespace_entries(entries, identity)


def _child_dirs(parent: Path) -> list[Path]:
    try:
        return [path for path in parent.iterdir() if _is_present_dir(path)]
    except (FileNotFoundError, NotADirectoryError):
        return []


def _path_changed_since(path: str, since_ns: int) -> bool:
    stat = stat_present(path)
    # ctime also catches a source moved into place with an old mtime.
    return stat is not None and max(stat.st_mtime_ns, stat.st_ctime_ns) >= since_ns


def _changed_bundle_files(directory: Path | str, since_ns: int) -> Iterator[Path]:
    try:
        with os.scandir(directory) as scan:
            children = list(scan)
    except (FileNotFoundError, NotADirectoryError):
        return
    for child in children:
        if child.is_dir(follow_symlinks=False):
            yield from _changed_bundle_files(child.path, since_ns)
        elif (
            child.name.endswith(".json")
            and _path_changed_since(child.path, since_ns)
            and not child.is_dir()
        ):
            yield Path(child.path)


def collect_owner_namespace_entries(
    entries: dict[str, dict[str, Any]],
    identity: AgentIdentitySnapshot,
) -> None:
    """Reserve configured and observed foreign owner roots.

    A root can already hold an ``auto_prefix`` entry derived from an
    imported artifact's own bare spelling (its first dotted segment, e.g.
    ``athena`` from ``athena.research.b``). That auto-prefix squats the root
    a container reservation must occupy, so it is displaced the same way a
    clan or agent-session container displaces one.
    """
    owner = identity.owner
    for machine_name in identity.sibling_machines:
        if owner is not None and machine_name == owner.machine_name:
            continue
        _reserve_owner_namespace_root(
            entries,
            machine_name,
            owner_namespace_entry(
                machine_name,
                namespace_kind="sibling_machine",
            ),
        )

    for entry in tuple(entries.values()):
        if not isinstance(entry, dict):
            continue
        source_owner = source_owner_from_payload(entry)
        if source_owner is not None:
            if owner is not None and source_owner.username == owner.username:
                if source_owner.machine_name != owner.machine_name:
                    _reserve_owner_namespace_root(
                        entries,
                        source_owner.machine_name,
                        owner_namespace_entry(
                            source_owner.machine_name,
                            namespace_kind="sibling_machine",
                            source_owner=source_owner,
                        ),
                    )
            else:
                root = f"{source_owner.username}.{source_owner.machine_name}"
                _reserve_owner_namespace_root(
                    entries,
                    root,
                    owner_namespace_entry(
                        root,
                        namespace_kind="foreign_username",
                        source_owner=source_owner,
                    ),
                )
        legacy_machine = entry.get("legacy_source_machine")
        if isinstance(legacy_machine, str) and legacy_machine:
            _reserve_owner_namespace_root(
                entries,
                legacy_machine,
                owner_namespace_entry(
                    legacy_machine,
                    namespace_kind="legacy_source_machine",
                ),
            )


def _reserve_owner_namespace_root(
    entries: dict[str, dict[str, Any]],
    root: str,
    container_entry: dict[str, Any],
) -> None:
    if promote_container_over_auto_prefix(entries, root, container_entry):
        return
    entries.setdefault(root, container_entry)


def _localize_clan(
    clan: tuple[str, str] | None,
    payload: dict[str, Any],
    identity: AgentIdentitySnapshot,
) -> tuple[str, str] | None:
    if clan is None:
        return None
    name, generation = clan
    localized = localize_payload_name(name, payload, identity)
    return None if localized is None else (localized, generation)


def _localize_optional_name(
    name: str | None,
    payload: dict[str, Any],
    identity: AgentIdentitySnapshot,
) -> str | None:
    return None if name is None else localize_payload_name(name, payload, identity)


def _localize_names(
    names: set[str],
    payload: dict[str, Any],
    identity: AgentIdentitySnapshot,
) -> set[str]:
    localized: set[str] = set()
    for name in names:
        value = localize_payload_name(name, payload, identity)
        if value is not None:
            localized.add(value)
    return localized
