"""Inventory unpublished sidecar paths and write a verified backup."""

from __future__ import annotations

from hashlib import sha256
from json import loads
from pathlib import Path
import shutil
from typing import Any

from sase.agents_sync._publication_replay_recovery_support import (
    file_bytes,
    git_optional_bytes,
    git_text,
    read_merge_base_runs,
    replay_run_field,
    replay_value_bytes,
)
from sase.agents_sync._publication_replay_recovery_types import (
    BUNDLE_NAME,
    CHECKSUMS_NAME,
    COMPLETE_STAGE,
    MUTATION_STAGES,
    OBJECTS_DIR,
    PRESERVED_DIR,
    PROGRESS_NAME,
    REVISIONS_NAME,
    VERIFIED_STAGE,
    read_json,
    read_progress,
    write_progress,
)
from sase.agents_sync.git import GitBytesRunner, GitRunner
from sase.agents_sync.git_sync_ops import agents_ahead_count, agents_git_error
from sase.agents_sync.io import AgentsSyncFormatError, atomic_write_json
from sase.agents_sync.publication_validation import snapshot_path
from sase.agents_sync.publication_hoods import sharded_hood_root
from sase.agents_sync.v2_io import read_hood_snapshot
from sase.agents_sync.v2_snapshot_io import (
    MAX_SNAPSHOT_READ_BYTES,
    decode_hood_snapshot_bytes,
)
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.core.agent_publication_recovery import (
    REPLAY_BYTES_REFUSE,
    REPLAY_HOOD_ACTION_MERGE,
    ReplayByteDivergenceDecision,
    ReplayHoodMergeDecision,
    ReplayPathClassification,
    decide_replay_byte_divergence,
    decide_replay_hood_merge,
)


def observe_clone(repo: Path, git_runner: GitRunner) -> dict[str, Any]:
    head = git_text(repo, git_runner, ["rev-parse", "HEAD"], "replay_head")
    upstream = git_text(
        repo, git_runner, ["rev-parse", "@{upstream}"], "replay_upstream"
    )
    behind_result = git_runner(
        repo,
        ["rev-list", "--count", "HEAD..@{upstream}"],
        op="agents_sync.replay_behind",
    )
    try:
        behind = (
            int(behind_result.stdout.strip()) if behind_result.returncode == 0 else 0
        )
    except ValueError:
        behind = 0
    unpublished = _git_lines(
        repo,
        git_runner,
        ["rev-list", "--reverse", "@{upstream}..HEAD"],
        "replay_unpublished",
    )
    merge_base_result = git_runner(
        repo,
        ["merge-base", "HEAD", "@{upstream}"],
        op="agents_sync.replay_merge_base",
    )
    merge_base = (
        merge_base_result.stdout.strip()
        if merge_base_result.returncode == 0 and merge_base_result.stdout.strip()
        else None
    )
    return {
        "head": head,
        "upstream": upstream,
        "ahead": agents_ahead_count(repo, git_runner),
        "behind": behind,
        "unpublished": unpublished,
        "merge_base": merge_base,
    }


def collect_paths(repo: Path, git_runner: GitRunner) -> tuple[str, ...]:
    names: list[str] = []
    for args, op in (
        (["diff", "--name-only", "@{upstream}...HEAD"], "replay_commit_paths"),
        (["diff", "--name-only"], "replay_unstaged_paths"),
        (["diff", "--cached", "--name-only"], "replay_staged_paths"),
        (
            ["ls-files", "--others", "--exclude-standard"],
            "replay_untracked_paths",
        ),
    ):
        names.extend(_git_lines(repo, git_runner, args, op))
    return tuple(dict.fromkeys(names))


def ensure_backup(
    repo: Path,
    backup_root: Path,
    expected_head: str,
    observed: dict[str, Any],
    classified: ReplayPathClassification,
    hoods: tuple[str, ...],
    refused: tuple[str, ...],
    git_runner: GitRunner,
) -> None:
    existing = read_progress(backup_root)
    if existing is not None:
        if existing.get("expected_head") not in {expected_head, observed["head"]}:
            raise AgentsSyncFormatError(
                "backup directory belongs to a different HEAD; choose a new directory"
            )
        if existing.get("stage") in {
            VERIFIED_STAGE,
            *MUTATION_STAGES,
            COMPLETE_STAGE,
        }:
            return
    if observed["ahead"] > 0:
        bundle = backup_root / BUNDLE_NAME
        created = git_runner(
            repo,
            ["bundle", "create", str(bundle), "@{upstream}..HEAD"],
            op="agents_sync.replay_bundle",
        )
        if created.returncode != 0:
            raise AgentsSyncFormatError(
                agents_git_error("could not create unpublished bundle", created)
            )
        verified = git_runner(
            repo,
            ["bundle", "verify", str(bundle)],
            op="agents_sync.replay_bundle_verify",
        )
        if verified.returncode != 0:
            raise AgentsSyncFormatError(
                agents_git_error("unpublished bundle failed verification", verified)
            )
    preserved_root = backup_root / PRESERVED_DIR
    objects_root = backup_root / OBJECTS_DIR
    for relative in classified.owner_content:
        _copy_repo_file(repo, preserved_root, relative)
    for relative in classified.archive_object:
        _copy_repo_file(repo, objects_root, relative)
    atomic_write_json(
        backup_root / REVISIONS_NAME,
        {
            "head": observed["head"],
            "upstream": observed["upstream"],
            "merge_base": observed.get("merge_base"),
            "unpublished": list(observed["unpublished"]),
            "expected_head": expected_head,
        },
    )
    checksums = _checksum_tree(backup_root)
    atomic_write_json(backup_root / CHECKSUMS_NAME, checksums)
    write_progress(
        backup_root,
        {
            "schema_version": 1,
            "stage": VERIFIED_STAGE,
            "expected_head": expected_head,
            "observed_head": observed["head"],
            "upstream": observed["upstream"],
            "merge_base": observed.get("merge_base"),
            "unpublished": list(observed["unpublished"]),
            "hoods": list(hoods),
            "browsing": list(classified.browsing),
            "owner_content": list(classified.owner_content),
            "archive_object": list(classified.archive_object),
            "unknown": list(classified.unknown),
            "refused": list(refused),
        },
    )


def verify_backup(backup_root: Path) -> tuple[bool, str | None]:
    checksums_path = backup_root / CHECKSUMS_NAME
    if not checksums_path.is_file():
        return False, "backup checksums are missing"
    recorded = read_json(checksums_path)
    if not isinstance(recorded, dict):
        return False, "backup checksums are not an object"
    current = _checksum_tree(backup_root)
    for relative, digest in recorded.items():
        if not isinstance(relative, str) or not isinstance(digest, str):
            return False, "backup checksums are malformed"
        if relative in {PROGRESS_NAME, CHECKSUMS_NAME}:
            continue
        if current.get(relative) != digest:
            return False, f"backup checksum mismatch for {relative}"
    return True, None


def refused_same_run_divergences(
    repo: Path,
    owner: AgentOwnerIdentity,
    hoods: tuple[str, ...],
    owner_content: tuple[str, ...],
    merge_base: str | None,
    git_bytes_runner: GitBytesRunner,
) -> tuple[str, ...]:
    del owner_content
    refused: list[str] = []
    for hood in hoods:
        base_runs = read_merge_base_runs(
            repo, owner, (hood,), merge_base, git_bytes_runner
        )
        relative = snapshot_path(owner, hood)
        local = repo / relative
        if not local.is_file():
            continue
        upstream_bytes = git_optional_bytes(
            repo,
            git_bytes_runner,
            ["show", f"@{{upstream}}:{relative}"],
            "replay_upstream_snap",
        )
        if upstream_bytes is None:
            continue
        if len(upstream_bytes) > MAX_SNAPSHOT_READ_BYTES:
            refused.append(
                f"{hood}: upstream snapshot exceeds the byte limit "
                f"({MAX_SNAPSHOT_READ_BYTES} bytes)"
            )
            continue
        try:
            upstream_snapshot = decode_hood_snapshot_bytes(
                upstream_bytes, label=f"upstream snapshot {hood!r}"
            )
        except (OSError, UnicodeDecodeError, AgentsSyncFormatError, ValueError) as exc:
            refused.append(f"{hood}: could not decode upstream snapshot: {exc}")
            continue
        merge: ReplayHoodMergeDecision = decide_replay_hood_merge(
            local_owner_username=owner.username,
            local_owner_machine=owner.machine_name,
            local_hood=hood,
            upstream_owner_username=upstream_snapshot.owner.username,
            upstream_owner_machine=upstream_snapshot.owner.machine_name,
            upstream_hood=upstream_snapshot.local_hood,
        )
        if merge.action != REPLAY_HOOD_ACTION_MERGE:
            refused.append(f"{hood}: {merge.reason}")
            continue
        local_snapshot = read_hood_snapshot(local)
        local_runs = {run.global_name: run for run in local_snapshot.runs}
        for run in upstream_snapshot.runs:
            local_run = local_runs.get(run.global_name)
            if local_run is None:
                continue
            base_run = base_runs.get(run.global_name)
            if base_run is not None:
                for field in (
                    "state",
                    "started_at",
                    "finished_at",
                    "dismissed_at",
                    "metadata",
                    "commits",
                ):
                    current_value = replay_run_field(local_run, field)
                    previous_value = replay_run_field(run, field)
                    base_value = replay_run_field(base_run.record, field)
                    field_decision = decide_replay_byte_divergence(
                        replay_value_bytes(current_value),
                        replay_value_bytes(previous_value),
                        base=replay_value_bytes(base_value),
                    )
                    if field_decision.action == REPLAY_BYTES_REFUSE:
                        refused.append(
                            f"{run.global_name}:{field}: {field_decision.reason}"
                        )
            current_files = dict(local_run.files)
            previous_files = dict(run.files)
            for kind in current_files.keys() | previous_files.keys():
                current_ref = current_files.get(kind)
                previous_ref = previous_files.get(kind)
                current_bytes = (
                    file_bytes(repo / current_ref.path)
                    if current_ref is not None
                    else None
                )
                previous_bytes = (
                    git_optional_bytes(
                        repo,
                        git_bytes_runner,
                        ["show", f"@{{upstream}}:{previous_ref.path}"],
                        "replay_upstream_run",
                    )
                    if previous_ref is not None
                    else None
                )
                if current_bytes is None and previous_bytes is None:
                    continue
                run_decision: ReplayByteDivergenceDecision = (
                    decide_replay_byte_divergence(
                        current_bytes or b"",
                        previous_bytes or b"",
                        base=base_run.payloads.get(kind) if base_run else None,
                    )
                )
                if run_decision.action == REPLAY_BYTES_REFUSE:
                    refused.append(f"{run.global_name}:{kind}: {run_decision.reason}")
    refused.extend(_research_layout_divergences(repo, owner, hoods, git_bytes_runner))
    return tuple(refused)


def research_layout_directory_divergences(
    preserved_root: Path,
    live_root: Path,
    owner: AgentOwnerIdentity,
) -> tuple[str, ...]:
    """Recheck research layout divergences between preserved and live snapshots."""

    preserved_by_path, preserved_errors = _read_research_layout_snapshots(
        preserved_root, owner, side_label="preserved"
    )
    if preserved_errors:
        return preserved_errors
    live_by_path, live_errors = _read_research_layout_snapshots(
        live_root, owner, side_label="live"
    )
    if live_errors:
        return live_errors
    return _compare_research_layouts(
        preserved_by_path,
        live_by_path,
        local_label="preserved",
        upstream_label="live",
    )


def _read_research_layout_snapshots(
    root: Path,
    owner: AgentOwnerIdentity,
    *,
    side_label: str,
) -> tuple[dict[str, dict[str, str]], tuple[str, ...]]:
    hood_root = (
        root / "users" / owner.username / "machines" / owner.machine_name / "hoods"
    )
    by_path: dict[str, dict[str, str]] = {}
    for candidate in sorted(hood_root.iterdir()) if hood_root.is_dir() else ():
        hood = candidate.name
        if sharded_hood_root(hood) != "research":
            continue
        snapshot_file = candidate / "snapshot.json"
        if not snapshot_file.is_file():
            continue
        try:
            snapshot = read_hood_snapshot(snapshot_file)
        except (OSError, UnicodeDecodeError, AgentsSyncFormatError, ValueError) as exc:
            return {}, (
                f"{hood}: could not validate {side_label} research snapshot: {exc}",
            )
        by_path[hood] = {run.global_name: run.source_run_id for run in snapshot.runs}
    return by_path, ()


def _research_layout_divergences(
    repo: Path,
    owner: AgentOwnerIdentity,
    hoods: tuple[str, ...],
    git_bytes_runner: GitBytesRunner,
) -> tuple[str, ...]:
    """Refuse a replay where a research run moved between snapshot paths."""

    if not any(sharded_hood_root(hood) == "research" for hood in hoods):
        return ()
    local_by_path, local_errors = _read_research_layout_snapshots(
        repo, owner, side_label="local"
    )
    if local_errors:
        return local_errors

    listing = git_optional_bytes(
        repo,
        git_bytes_runner,
        [
            "ls-tree",
            "-r",
            "--name-only",
            "@{upstream}",
            "--",
            f"users/{owner.username}/machines/{owner.machine_name}/hoods",
        ],
        "replay_research_layout",
    )
    if listing is None:
        return (
            "could not enumerate the upstream research layout; "
            "refusing ambiguous mixed-layout replay",
        )
    upstream_by_path: dict[str, dict[str, str]] = {}
    for raw_path in listing.decode("utf-8", errors="replace").splitlines():
        parts = Path(raw_path).parts
        if (
            len(parts) != 7
            or parts[:5]
            != ("users", owner.username, "machines", owner.machine_name, "hoods")
            or parts[6] != "snapshot.json"
            or sharded_hood_root(parts[5]) != "research"
        ):
            continue
        raw = git_optional_bytes(
            repo,
            git_bytes_runner,
            ["show", f"@{{upstream}}:{raw_path}"],
            "replay_upstream_snap",
        )
        if raw is None:
            return (
                f"{parts[5]}: could not read listed upstream research snapshot "
                f"{raw_path!r}; refusing ambiguous mixed-layout replay",
            )
        if len(raw) > MAX_SNAPSHOT_READ_BYTES:
            return (
                f"{parts[5]}: upstream snapshot exceeds the byte limit "
                f"({MAX_SNAPSHOT_READ_BYTES} bytes)",
            )
        try:
            snapshot = decode_hood_snapshot_bytes(
                raw, label=f"upstream snapshot {parts[5]!r}"
            )
        except AgentsSyncFormatError as exc:
            return (
                f"{parts[5]}: could not validate upstream research snapshot: {exc}",
            )
        upstream_by_path[parts[5]] = {
            run.global_name: run.source_run_id for run in snapshot.runs
        }
    return _compare_research_layouts(local_by_path, upstream_by_path)


def _compare_research_layouts(
    local_by_path: dict[str, dict[str, str]],
    upstream_by_path: dict[str, dict[str, str]],
    *,
    local_label: str = "local",
    upstream_label: str = "upstream",
) -> tuple[str, ...]:
    diagnostics = _duplicate_layout_identities(
        local_by_path,
        upstream_by_path,
        local_label=local_label,
        upstream_label=upstream_label,
    )
    local_paths = _identity_paths(local_by_path, by_source=False)
    upstream_paths = _identity_paths(upstream_by_path, by_source=False)
    moved = sorted(
        name
        for name in local_paths.keys() & upstream_paths.keys()
        if local_paths[name] != upstream_paths[name]
    )
    diagnostics.extend(
        f"research run {name!r} moved from {upstream_paths[name]!r} to "
        f"{local_paths[name]!r}; refusing ambiguous mixed-layout replay"
        for name in moved
    )
    moved_globals = set(moved)
    local_ids = _identity_paths(local_by_path, by_source=True)
    upstream_ids = _identity_paths(upstream_by_path, by_source=True)
    for source_id in sorted(local_ids.keys() & upstream_ids.keys()):
        if local_ids[source_id] == upstream_ids[source_id]:
            continue
        local_global = _global_for_source(local_by_path, source_id)
        upstream_global = _global_for_source(upstream_by_path, source_id)
        if local_global in moved_globals or upstream_global in moved_globals:
            continue
        diagnostics.append(
            f"research run identity {source_id!r} moved from "
            f"{upstream_ids[source_id]!r} to {local_ids[source_id]!r}; "
            "refusing ambiguous mixed-layout replay"
        )
    return tuple(diagnostics)


def _duplicate_layout_identities(
    local_by_path: dict[str, dict[str, str]],
    upstream_by_path: dict[str, dict[str, str]],
    *,
    local_label: str = "local",
    upstream_label: str = "upstream",
) -> list[str]:
    """Refuse research layouts that repeat one identity across shard paths."""

    diagnostics: list[str] = []
    for side, by_path in (
        (local_label, local_by_path),
        (upstream_label, upstream_by_path),
    ):
        globals_to_paths: dict[str, list[str]] = {}
        ids_to_paths: dict[str, list[str]] = {}
        for hood in sorted(by_path):
            for global_name, source_id in sorted(by_path[hood].items()):
                globals_to_paths.setdefault(global_name, []).append(hood)
                ids_to_paths.setdefault(source_id, []).append(hood)
        for global_name in sorted(globals_to_paths):
            paths = globals_to_paths[global_name]
            if len(paths) > 1:
                diagnostics.append(
                    f"{side} research run {global_name!r} appears in "
                    f"{', '.join(repr(path) for path in paths)}; "
                    "refusing ambiguous mixed-layout replay"
                )
        for source_id in sorted(ids_to_paths):
            paths = ids_to_paths[source_id]
            if len(paths) > 1:
                diagnostics.append(
                    f"{side} research run identity {source_id!r} appears in "
                    f"{', '.join(repr(path) for path in paths)}; "
                    "refusing ambiguous mixed-layout replay"
                )
    return diagnostics


def _identity_paths(
    by_path: dict[str, dict[str, str]], *, by_source: bool
) -> dict[str, str]:
    paths: dict[str, str] = {}
    for hood, names in by_path.items():
        for global_name, source_id in names.items():
            key = source_id if by_source else global_name
            paths.setdefault(key, hood)
    return paths


def _global_for_source(
    by_path: dict[str, dict[str, str]], source_id: str
) -> str | None:
    for names in by_path.values():
        for global_name, candidate in names.items():
            if candidate == source_id:
                return global_name
    return None


def _copy_repo_file(repo: Path, destination_root: Path, relative: str) -> None:
    source = repo / relative
    if not source.is_file():
        return
    destination = destination_root / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, destination)


def _checksum_tree(root: Path) -> dict[str, str]:
    checksums: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        if relative in {PROGRESS_NAME, CHECKSUMS_NAME}:
            continue
        checksums[relative] = sha256(path.read_bytes()).hexdigest()
    return checksums


def _git_lines(
    repo: Path, git_runner: GitRunner, args: list[str], op: str
) -> tuple[str, ...]:
    result = git_runner(repo, args, op=f"agents_sync.{op}")
    if result.returncode != 0:
        return ()
    return tuple(line for line in result.stdout.splitlines() if line)
