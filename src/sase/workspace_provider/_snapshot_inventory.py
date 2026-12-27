"""Strict, read-only checkout discovery for a stopped writer."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase._linked_repo_env import (
    META_REPO_KEYS,
    is_legacy_static_linked_repo_record,
    repo_dir_from_entry,
)
from sase._linked_repo_markers import OPENED_LINKED_FILENAME, OPENED_SIBLINGS_FILENAME
from sase.workspace_provider._snapshot_git import git_output
from sase.workspace_provider._snapshot_model import PreservationError
from sase.workspace_provider._snapshot_nested import discover_nested_git_repos
from sase.workspace_provider.repo_snapshot import RepoSnapshot


@dataclass(frozen=True)
class _SnapshotInventory:
    roots: tuple[Path, ...]
    recorded: dict[Path, RepoSnapshot]
    errors: tuple[str, ...]


def _exists(path: Path) -> bool:
    """Only absence means an optional file or checkout has never appeared."""
    try:
        path.lstat()
    except FileNotFoundError:
        return False
    return True


def _inventory_file(path: Path) -> Iterator[str]:
    # The normal inventory tolerates broken files and entries. For a save,
    # neither a broken file nor an unknown entry can mean "no repositories".
    if path.name != "agent_meta.json" and not _exists(path):
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise PreservationError("expected an inventory object")
    if path.name == "agent_meta.json":
        keys = META_REPO_KEYS
    else:
        keys = ("linked_repos", "siblings")
        if not any(key in data for key in keys):
            raise PreservationError("missing opened repository list")
    for key in keys:
        entries = data.get(key, [])
        if not isinstance(entries, list):
            raise PreservationError(f"invalid {key} list")
        for entry in entries:
            if isinstance(entry, dict) and is_legacy_static_linked_repo_record(entry):
                continue
            directory = repo_dir_from_entry(entry)
            if not directory:
                raise PreservationError(f"missing checkout path in {key}")
            # Launch metadata also lists paths reserved for on-demand clones.
            # An open marker, baseline or prior snapshot always requires the root.
            if (
                path.name == "agent_meta.json"
                and key in {"linked_repos", "sibling_repos", "sidecar_repos"}
                and isinstance(entry, dict)
                and entry.get("auto_clone") is False
                and not _exists(Path(directory))
            ):
                continue
            yield directory


def _recorded_dirs(directory: Path, errors: list[str]) -> Iterator[str]:
    from sase.llm_provider.commit_finalizer_baseline import (
        FINALIZER_BASELINE_FILENAME,
        load_finalizer_baseline_records,
    )

    for name in ("agent_meta.json", OPENED_LINKED_FILENAME, OPENED_SIBLINGS_FILENAME):
        path = directory / name
        try:
            yield from _inventory_file(path)
        except (OSError, ValueError, PreservationError) as exc:
            errors.append(f"{path}: {exc}")
    baseline = directory / FINALIZER_BASELINE_FILENAME
    try:
        if _exists(baseline):
            records = load_finalizer_baseline_records(directory)
            if records is None:
                raise PreservationError("unreadable repository baseline")
            for repo in records:
                yield repo.path
    except (OSError, ValueError, PreservationError) as exc:
        errors.append(f"{baseline}: {exc}")


def snapshot_inventory(
    workspace: Path, record: Mapping[str, Any]
) -> _SnapshotInventory:
    """Combine the turn's records and physical clones, including nested clones."""
    errors: list[str] = []
    pending = [workspace]
    recorded: dict[Path, RepoSnapshot] = {}
    directories = [record.get("artifacts_dir")]
    interrupted = record.get("interrupted_turn")
    if isinstance(interrupted, Mapping):
        directories.extend(
            (interrupted.get("turn_dir"), interrupted.get("artifacts_dir"))
        )
    elif interrupted is not None:
        errors.append("invalid interrupted turn")
    for directory in dict.fromkeys(directories):
        if not isinstance(directory, str) or not Path(directory).is_absolute():
            errors.append("missing turn directory")
            continue
        pending.extend(Path(path) for path in _recorded_dirs(Path(directory), errors))

    # The ledger keeps verified references separately from the stop's
    # best-effort snapshots. Prefer the last readback when both exist.
    result = record.get("save_result")
    if result is not None and not isinstance(result, Mapping):
        errors.append("invalid save result")
    previous = result.get("snapshots", []) if isinstance(result, Mapping) else []
    for key, entries in (
        ("repo_diffs", record.get("repo_diffs", [])),
        ("snapshots", record.get("snapshots", [])),
        ("save_result.snapshots", previous),
    ):
        if not isinstance(entries, (list, tuple)):
            errors.append(f"invalid {key} inventory")
            continue
        for item in entries:
            repo = item.get("repo") if isinstance(item, Mapping) else None
            if not isinstance(repo, str) or not repo.strip():
                errors.append(f"missing repository root in {key}")
                continue
            path = Path(repo)
            pending.append(path)
            if key != "repo_diffs":
                saved = RepoSnapshot.from_record(item)
                if saved is not None:
                    if key == "save_result.snapshots" and not saved.manifest:
                        errors.append(f"{repo}: missing saved manifest locator")
                    recorded[path.resolve()] = saved

    roots: set[Path] = set()
    while pending:
        path = pending.pop()
        try:
            if not path.is_absolute():
                raise PreservationError("expected an absolute checkout path")
            root = path.resolve(strict=True)
            if root in roots:
                continue
            # An enclosing checkout must never stand in for a lost .git.
            top = git_output(root, "rev-parse", "--show-toplevel")
            if not top or Path(top).resolve(strict=True) != root:
                raise PreservationError("not a Git checkout root")
            roots.add(root)
            pending.extend(discover_nested_git_repos(root))
        except Exception as exc:  # Keep checking siblings even if discovery failed.
            errors.append(f"{path}: {exc}")
    return _SnapshotInventory(
        tuple(sorted(roots)), recorded, tuple(dict.fromkeys(errors))
    )
