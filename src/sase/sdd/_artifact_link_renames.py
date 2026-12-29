"""Consume artifact path renames into durable artifact-link indexes."""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any

from sase.agents_sync.io import atomic_write_json
from sase.core.rust import require_rust_binding
from sase.sdd._artifact_link_authorize import classify_machine_writable_sidecar_roots
from sase.sdd._artifact_link_cutover_state import artifact_link_indexes_imported
from sase.sdd._artifact_link_former_replay import former_operation_index
from sase.sdd._artifact_link_store_support import (
    ARTIFACT_LINK_ROW_SCHEMA_VERSION,
    canonicalize_artifact_link_ref,
    is_projected_row,
    kind_of_ref,
    read_artifact_link_index,
    sidecar_index_path,
    unique_rows,
    validate_artifact_link_row,
)
from sase.sdd._git import run_sdd_git
from sase.sdd.artifact_link_event_publisher import (
    artifact_link_alias_producer_id,
    artifact_link_machine_run_id,
    artifact_link_stable_fact_created_at,
    stable_artifact_link_operation_id,
)
from sase.sdd.referenced_by_index import REFERENCED_BY_LINKS_DIR

REPAIRABLE_RENAME_KINDS = frozenset({"plan", "research"})


@dataclass(frozen=True)
class _ArtifactLinkRename:
    """One sidecar artifact rename expressed in canonical artifact refs."""

    old_ref: str
    new_ref: str


@dataclass(frozen=True)
class _ArtifactLinkRenameReport:
    """Outcome of applying artifact-link rename rewrites."""

    renames: tuple[_ArtifactLinkRename, ...] = ()
    changed_indexes: tuple[Path, ...] = ()
    removed_indexes: tuple[Path, ...] = ()
    rewritten_rows: int = 0
    aggregate_changed: bool = False
    alias_events_queued: int = 0
    alias_event_errors: tuple[str, ...] = ()
    legacy_indexes_frozen: bool = False
    deferred_refs: int = 0
    skip_diagnostics: tuple[str, ...] = ()

    @property
    def changed_paths(self) -> tuple[Path, ...]:
        return tuple(dict.fromkeys((*self.changed_indexes, *self.removed_indexes)))

    @property
    def changed(self) -> bool:
        return bool(
            self.changed_indexes
            or self.removed_indexes
            or self.rewritten_rows
            or self.aggregate_changed
            or self.alias_events_queued
        )


def consume_recent_artifact_renames(
    store: Any,
    *,
    repo_root: Path,
    kind: str,
) -> _ArtifactLinkRenameReport:
    """Rewrite link indexes for renames introduced by the current HEAD commit."""

    renames = tuple(_current_head_renames(repo_root, kind=kind))
    return _apply_artifact_renames(
        store,
        renames,
        sidecar_roots=(repo_root,),
        require_machine_writable=True,
    )


def repair_historical_artifact_renames(
    store: Any,
    refs: Iterable[str],
    *,
    deadline: float | None = None,
    require_machine_writable: bool = False,
) -> _ArtifactLinkRenameReport:
    """Repair stale refs when a sidecar git rename explains the drift.

    ``deadline`` is a ``time.monotonic()`` timestamp. Once it expires, remaining
    eligible refs are counted in ``deferred_refs`` and skipped, but any
    renames already resolved in this call are still applied.
    """

    by_kind: dict[str, dict[str, str]] = {}
    resolved: list[_ArtifactLinkRename] = []
    deferred_refs = 0
    for raw_ref in refs:
        try:
            old_ref = canonicalize_artifact_link_ref(raw_ref)
        except (TypeError, ValueError, RuntimeError):
            continue
        kind = kind_of_ref(old_ref)
        if kind not in REPAIRABLE_RENAME_KINDS:
            continue
        root = store.sidecar_roots.get(kind)
        if root is None or not root.is_dir():
            continue
        if deadline is not None and time.monotonic() >= deadline:
            deferred_refs += 1
            continue
        if kind not in by_kind:
            by_kind[kind] = _historical_rename_map(root, kind=kind)
        history = by_kind[kind]
        new_ref = _follow_rename_chain(old_ref, history, root)
        if new_ref is None:
            continue
        resolved.append(_ArtifactLinkRename(old_ref=old_ref, new_ref=new_ref))
    return replace(
        _apply_artifact_renames(
            store,
            tuple(dict.fromkeys(resolved)),
            require_machine_writable=require_machine_writable,
        ),
        deferred_refs=deferred_refs,
    )


def _apply_artifact_renames(
    store: Any,
    renames: Iterable[_ArtifactLinkRename],
    *,
    sidecar_roots: Iterable[Path] | None = None,
    require_machine_writable: bool = False,
) -> _ArtifactLinkRenameReport:
    """Apply artifact ref rewrites across sidecar indexes and the aggregate."""

    ordered = tuple(
        _ArtifactLinkRename(
            old_ref=canonicalize_artifact_link_ref(rename.old_ref),
            new_ref=canonicalize_artifact_link_ref(rename.new_ref),
        )
        for rename in renames
        if rename.old_ref != rename.new_ref
    )
    if not ordered:
        return _ArtifactLinkRenameReport()
    mapping = {rename.old_ref: rename.new_ref for rename in ordered}
    allowed_roots = (
        None
        if sidecar_roots is None
        else {root.expanduser().resolve(strict=False) for root in sidecar_roots}
    )
    candidate_roots = {
        kind: root
        for kind, root in store.sidecar_roots.items()
        if allowed_roots is None
        or root.expanduser().resolve(strict=False) in allowed_roots
    }
    if require_machine_writable:
        writable_roots, skip_diagnostics = classify_machine_writable_sidecar_roots(
            candidate_roots
        )
    else:
        writable_roots = {
            kind: root.expanduser().resolve(strict=False)
            for kind, root in candidate_roots.items()
        }
        skip_diagnostics = ()
    changed_indexes: list[Path] = []
    removed_indexes: list[Path] = []
    rewritten_rows = 0
    alias_events_queued, alias_event_errors = _queue_alias_events(store, ordered)
    if artifact_link_indexes_imported(
        store.sidecar_roots,
        project_key=store.project_key,
    ):
        before = store.load_aggregate()
        after = store.rebuild_aggregate()
        return _ArtifactLinkRenameReport(
            renames=ordered,
            aggregate_changed=before != after,
            alias_events_queued=alias_events_queued,
            alias_event_errors=alias_event_errors,
            legacy_indexes_frozen=True,
            skip_diagnostics=skip_diagnostics,
        )
    for kind, root in candidate_roots.items():
        if kind not in writable_roots:
            continue
        changed = _rewrite_sidecar_indexes(root, mapping, kind=kind)
        changed_indexes.extend(changed.changed_indexes)
        removed_indexes.extend(changed.removed_indexes)
        rewritten_rows += changed.rewritten_rows

    if skip_diagnostics and not alias_events_queued:
        applied = tuple(
            rename
            for rename in ordered
            if kind_of_ref(rename.old_ref) in writable_roots
            or kind_of_ref(rename.new_ref) in writable_roots
        )
    else:
        applied = ordered
    aggregate_changed = _rewrite_aggregate(store, mapping)
    if changed_indexes or removed_indexes:
        # Sidecar rows are authoritative for document-shaped refs; rebuild before
        # the final aggregate rewrite so aggregate-only rows can still follow.
        store.rebuild_aggregate()
        aggregate_changed = _rewrite_aggregate(store, mapping) or aggregate_changed
    return _ArtifactLinkRenameReport(
        renames=applied,
        changed_indexes=tuple(dict.fromkeys(changed_indexes)),
        removed_indexes=tuple(dict.fromkeys(removed_indexes)),
        rewritten_rows=rewritten_rows,
        aggregate_changed=aggregate_changed,
        alias_events_queued=alias_events_queued,
        alias_event_errors=alias_event_errors,
        legacy_indexes_frozen=False,
        skip_diagnostics=skip_diagnostics,
    )


def _queue_alias_events(
    store: Any,
    renames: Iterable[_ArtifactLinkRename],
) -> tuple[int, tuple[str, ...]]:
    """Queue canonical alias events for the new event-lane reducer."""

    from sase.sdd.artifact_link_outbox import append_artifact_link_outbox_event

    producer = artifact_link_alias_producer_id()
    run_id = artifact_link_machine_run_id()
    queued = 0
    errors: list[str] = []
    try:
        former_operations = former_operation_index(store)
    except Exception as exc:  # noqa: BLE001 - keep legacy repair available.
        return 0, (str(exc),)
    for rename in renames:
        try:
            if former_operations.holds(partial(_alias_operation_id, rename)):
                # Already recorded, exactly like a replay under the current key.
                queued += 1
                continue
            append_artifact_link_outbox_event(
                project_key=str(store.project_key),
                agent_name=producer,
                run_id=run_id,
                event=_alias_event_for_rename(str(store.project_key), rename),
            )
            queued += 1
        except Exception as exc:  # noqa: BLE001 - keep legacy repair available.
            errors.append(f"{rename.old_ref} -> {rename.new_ref}: {exc}")
    return queued, tuple(errors)


def _alias_event_for_rename(
    project_key: str,
    rename: _ArtifactLinkRename,
) -> dict[str, Any]:
    operation_id = _alias_operation_id(rename, project_key)
    producer = artifact_link_alias_producer_id()
    event = {
        "schema_version": int(
            require_rust_binding("artifact_link_event_schema_version")()
        ),
        "project_key": project_key,
        "operation_id": operation_id,
        "created_by": producer,
        "origin": "migrated",
        "created_at": artifact_link_stable_fact_created_at(),
        "kind": {
            "type": "alias",
            "old_ref": rename.old_ref,
            "new_ref": rename.new_ref,
        },
    }
    return dict(require_rust_binding("artifact_link_event_canonicalize")(event))


def _alias_operation_id(rename: _ArtifactLinkRename, project_key: str) -> str:
    return stable_artifact_link_operation_id(
        "artifact-link-alias", project_key, rename.old_ref, rename.new_ref
    )


@dataclass(frozen=True)
class _SidecarRewriteReport:
    changed_indexes: tuple[Path, ...] = ()
    removed_indexes: tuple[Path, ...] = ()
    rewritten_rows: int = 0


def _rewrite_sidecar_indexes(
    repo_root: Path,
    mapping: Mapping[str, str],
    *,
    kind: str,
) -> _SidecarRewriteReport:
    root = repo_root.expanduser().resolve(strict=False)
    links_root = root / REFERENCED_BY_LINKS_DIR
    if not links_root.is_dir():
        return _SidecarRewriteReport()
    pending: dict[Path, list[dict[str, Any]]] = {}
    pending_refs: dict[Path, str] = {}
    changed_sources: set[Path] = set()
    moved_sources: set[Path] = set()
    rewritten_rows = 0
    for path in sorted(links_root.rglob("*.json")):
        relative = path.relative_to(links_root).as_posix()
        if not relative.endswith(".json"):
            continue
        fallback_ref = f"{kind}:{relative[: -len('.json')]}"
        try:
            index = read_artifact_link_index(path, artifact_ref=fallback_ref)
        except Exception:  # noqa: BLE001 - health checks report malformed indexes.
            continue
        old_artifact_ref = str(index["artifact_ref"])
        new_artifact_ref = _rewrite_ref(old_artifact_ref, mapping)
        rows: list[dict[str, Any]] = []
        changed = new_artifact_ref != old_artifact_ref
        for raw in index.get("rows", []):
            row = dict(raw)
            rewritten = _rewrite_row(row, mapping)
            if rewritten is None:
                if row != rewritten:
                    changed = True
                continue
            if rewritten != row:
                changed = True
                rewritten_rows += 1
            rows.append(rewritten)
        if not changed:
            continue
        target_path = sidecar_index_path(root, new_artifact_ref)
        pending.setdefault(target_path, []).extend(rows)
        pending_refs[target_path] = new_artifact_ref
        changed_sources.add(path)
        if target_path != path:
            moved_sources.add(path)

    changed_indexes: list[Path] = []
    removed_indexes: list[Path] = []
    for target_path, rows in sorted(
        pending.items(), key=lambda item: item[0].as_posix()
    ):
        artifact_ref = pending_refs[target_path]
        base_rows: list[dict[str, Any]] = []
        if target_path.is_file() and target_path not in changed_sources:
            try:
                base = read_artifact_link_index(target_path, artifact_ref=artifact_ref)
                base_rows = [dict(row) for row in base.get("rows", [])]
            except Exception:  # noqa: BLE001 - prefer writing the validated repair.
                base_rows = []
        desired = {
            "schema_version": ARTIFACT_LINK_ROW_SCHEMA_VERSION,
            "artifact_ref": artifact_ref,
            "rows": unique_rows((*base_rows, *rows)),
        }
        current = None
        if target_path.is_file():
            try:
                current = read_artifact_link_index(
                    target_path, artifact_ref=artifact_ref
                )
            except Exception:  # noqa: BLE001 - write a repaired index below.
                current = None
        if current != desired:
            atomic_write_json(target_path, desired)
            changed_indexes.append(target_path)

    for path in sorted(moved_sources):
        if path in pending:
            continue
        if path.exists():
            path.unlink()
            removed_indexes.append(path)

    return _SidecarRewriteReport(
        changed_indexes=tuple(dict.fromkeys(changed_indexes)),
        removed_indexes=tuple(dict.fromkeys(removed_indexes)),
        rewritten_rows=rewritten_rows,
    )


def _rewrite_aggregate(store: Any, mapping: Mapping[str, str]) -> bool:
    current = store.load_aggregate()
    rows = current.get("rows")
    if not isinstance(rows, list):
        return False
    rewritten_rows: list[dict[str, Any]] = []
    changed = False
    for raw in rows:
        if not isinstance(raw, dict):
            continue
        if is_projected_row(raw):
            # Recomputed on the next rebuild, never rewritten: a rewrite here
            # would persist a repair the source fact does not support.
            rewritten_rows.append(dict(raw))
            continue
        rewritten = _rewrite_row(raw, mapping)
        if rewritten is None:
            changed = True
            continue
        if rewritten != raw:
            changed = True
        rewritten_rows.append(rewritten)
    if not changed:
        return False
    store._write_aggregate(  # noqa: SLF001 - package-private repair primitive.
        {
            "schema_version": ARTIFACT_LINK_ROW_SCHEMA_VERSION,
            "rows": unique_rows(rewritten_rows),
        }
    )
    return True


def _rewrite_row(
    row: Mapping[str, Any],
    mapping: Mapping[str, str],
) -> dict[str, Any] | None:
    rewritten = dict(row)
    for key in ("source_ref", "target_ref"):
        value = str(rewritten.get(key) or "")
        if value in mapping:
            rewritten[key] = mapping[value]
    if rewritten.get("source_ref") == rewritten.get("target_ref"):
        return None
    try:
        return validate_artifact_link_row(rewritten)
    except (TypeError, ValueError, RuntimeError):
        return None


def _rewrite_ref(ref: str, mapping: Mapping[str, str]) -> str:
    return mapping.get(ref, ref)


def _current_head_renames(
    repo_root: Path, *, kind: str
) -> tuple[_ArtifactLinkRename, ...]:
    result = run_sdd_git(
        [
            "diff-tree",
            "--root",
            "--no-commit-id",
            "--name-status",
            "-r",
            "-M",
            "HEAD",
            "--",
        ],
        cwd=repo_root,
        check=False,
        capture_output=True,
        text=True,
        op="sdd.artifact_links.renames",
    )
    if result.returncode != 0:
        return ()
    return _parse_name_status_renames(str(result.stdout or ""), kind=kind)


def _historical_rename_map(repo_root: Path, *, kind: str) -> dict[str, str]:
    result = run_sdd_git(
        [
            "log",
            "--all",
            "--format=",
            "--name-status",
            "--find-renames",
            "-M",
            "--diff-filter=R",
            "--",
        ],
        cwd=repo_root,
        check=False,
        capture_output=True,
        text=True,
        op="sdd.artifact_links.rename_history",
    )
    if result.returncode != 0:
        return {}
    mapping: dict[str, str] = {}
    for rename in _parse_name_status_renames(str(result.stdout or ""), kind=kind):
        mapping.setdefault(rename.old_ref, rename.new_ref)
    return mapping


def _parse_name_status_renames(
    output: str,
    *,
    kind: str,
) -> tuple[_ArtifactLinkRename, ...]:
    renames: list[_ArtifactLinkRename] = []
    for raw_line in output.splitlines():
        if not raw_line.startswith("R"):
            continue
        parts = raw_line.split("\t")
        if len(parts) != 3:
            continue
        old_ref = _artifact_ref_for_sidecar_path(kind, parts[1])
        new_ref = _artifact_ref_for_sidecar_path(kind, parts[2])
        if old_ref is None or new_ref is None or old_ref == new_ref:
            continue
        renames.append(_ArtifactLinkRename(old_ref=old_ref, new_ref=new_ref))
    return tuple(renames)


def _artifact_ref_for_sidecar_path(kind: str, relpath: str) -> str | None:
    path = Path(relpath)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        return None
    if path.parts[:1] == (REFERENCED_BY_LINKS_DIR,):
        return None
    return canonicalize_artifact_link_ref(f"{kind}:{path.as_posix()}")


def _follow_rename_chain(
    old_ref: str,
    history: Mapping[str, str],
    repo_root: Path,
) -> str | None:
    seen = {old_ref}
    current = old_ref
    for _ in range(20):
        candidate = history.get(current)
        if candidate is None or candidate in seen:
            return None
        seen.add(candidate)
        root = repo_root.expanduser().resolve(strict=False)
        _kind, _sep, relpath = candidate.partition(":")
        if relpath and (root / relpath).is_file():
            return candidate
        current = candidate
    return None


__all__ = [
    "REPAIRABLE_RENAME_KINDS",
    "consume_recent_artifact_renames",
    "repair_historical_artifact_renames",
]
