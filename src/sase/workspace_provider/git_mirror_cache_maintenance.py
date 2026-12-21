"""Filesystem accounting and safe eviction for the disposable mirror cache."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
import fcntl
import os
from pathlib import Path
import shutil
import time
import uuid
from typing import Any
from collections.abc import Iterator

from sase.core.rust import require_rust_binding
from sase.workspace_provider._git_mirror_store import (
    LAST_USED_STAMP,
    MirrorRootError,
    default_mirror_cache_root,
    fallback_mirror_cache_root,
    lock_path_for_key,
)

_POLICY_VERSION = 1
_OWNER = "git_mirror_cache"


@dataclass(frozen=True)
class MirrorCacheEntry:
    """One keyed cache directory and its observed physical allocation."""

    key: str
    path: Path
    physical_bytes: int
    exclusive_bytes: int
    last_used: int | None
    contained: bool
    diagnostics: tuple[str, ...] = ()


@dataclass(frozen=True)
class MirrorCacheMeasurement:
    """Aggregate allocation for one cache root."""

    physical_bytes: int
    exclusive_bytes: int
    entries: tuple[MirrorCacheEntry, ...]
    complete: bool = True
    diagnostics: tuple[str, ...] = ()


@dataclass(frozen=True)
class MirrorReapResult:
    """One preview or apply pass over a cache root."""

    root: Path
    apply: bool
    entries: tuple[Mapping[str, Any], ...]
    selected: int
    removed: int
    physical_bytes: int
    reclaimable_bytes: int
    reclaimed_bytes: int
    skip_reasons: tuple[str, ...]
    errors: tuple[str, ...]
    complete: bool


def mirror_cache_roots(*, env: Mapping[str, str] | None = None) -> tuple[Path, ...]:
    """Return the preferred and same-device fallback cache roots."""

    return tuple(
        dict.fromkeys(
            (
                default_mirror_cache_root(env=env),
                fallback_mirror_cache_root(env=env),
            )
        )
    )


def measure_mirror_cache_root(root: Path) -> MirrorCacheMeasurement:
    """Measure cache mirrors once per physical inode, including hardlinks."""

    if not root.exists() and not root.is_symlink():
        return MirrorCacheMeasurement(0, 0, ())
    root_error = _validate_root(root)
    if root_error is not None:
        return MirrorCacheMeasurement(0, 0, (), False, (root_error,))
    entries, diagnostics = _discover_entries(root)
    physical = 0
    exclusive = 0
    inode_keys: set[tuple[int, int]] = set()
    measured_entries: list[MirrorCacheEntry] = []
    complete = not diagnostics
    for key, path, contained in entries:
        if not contained:
            measured_entries.append(MirrorCacheEntry(key, path, 0, 0, None, False))
            continue
        measured, inode_keys, errors = _measure_tree(path, inode_keys)
        entry = MirrorCacheEntry(
            key=key,
            path=path,
            physical_bytes=measured[0],
            exclusive_bytes=measured[1],
            last_used=_last_used(path),
            contained=True,
            diagnostics=tuple(errors),
        )
        measured_entries.append(entry)
        physical += entry.physical_bytes
        exclusive += entry.exclusive_bytes
        diagnostics.extend(errors)
        complete = complete and not errors
    return MirrorCacheMeasurement(
        physical_bytes=physical,
        exclusive_bytes=exclusive,
        entries=tuple(measured_entries),
        complete=complete,
        diagnostics=tuple(diagnostics),
    )


def reap_mirror_cache_root(
    root: Path,
    *,
    apply: bool,
    cap_bytes: int,
    idle_ttl_seconds: int,
    available_bytes: int | None = None,
    target_available_bytes: int | None = None,
) -> MirrorReapResult:
    """Ask Rust for the eviction decision and safely apply contained entries."""

    measurement = measure_mirror_cache_root(root)
    if not root.exists() and not root.is_symlink():
        return MirrorReapResult(root, apply, (), 0, 0, 0, 0, 0, (), (), True)
    decisions = _decide_evictions(
        now=int(time.time()),
        cap_bytes=cap_bytes,
        idle_ttl_seconds=idle_ttl_seconds,
        available_bytes=available_bytes,
        target_available_bytes=target_available_bytes,
        entries=measurement.entries,
        root=root,
    )
    by_key = {entry.key: entry for entry in measurement.entries}
    details: list[Mapping[str, Any]] = []
    skip_reasons: list[str] = []
    errors = list(measurement.diagnostics)
    selected = removed = reclaimable = reclaimed = 0
    for decision in decisions:
        key = str(decision.get("key") or "")
        entry = by_key.get(key)
        evict = bool(decision.get("evict"))
        reason = str(decision.get("reason") or "keep")
        if entry is None:
            errors.append(f"Rust eviction decision named unknown mirror key {key!r}")
            continue
        did_remove = False
        detail: dict[str, Any] = {
            "key": key,
            "path": str(entry.path),
            "evict": evict,
            "reason": reason,
            "physical_bytes": entry.physical_bytes,
            "exclusive_bytes": entry.exclusive_bytes,
            "removed": False,
            "reclaimed_bytes": 0,
        }
        if evict:
            selected += 1
            reclaimable += entry.exclusive_bytes
            if apply:
                try:
                    with _exclusive_key_lock(root, key):
                        _remove_contained_mirror(root, entry.path)
                    did_remove = True
                    removed += 1
                    reclaimed += entry.exclusive_bytes
                except BlockingIOError:
                    reason = "busy"
                    skip_reasons.append(f"{key}: busy")
                except (OSError, MirrorRootError) as exc:
                    errors.append(f"{key}: {type(exc).__name__}: {exc}")
            else:
                detail["reclaimed_bytes"] = entry.exclusive_bytes
        elif reason in {"busy", "uncontained"}:
            skip_reasons.append(f"{key}: {reason}")
        detail["reason"] = reason
        detail["removed"] = did_remove
        details.append(detail)
    return MirrorReapResult(
        root=root,
        apply=apply,
        entries=tuple(details),
        selected=selected,
        removed=removed,
        physical_bytes=measurement.physical_bytes,
        reclaimable_bytes=reclaimable,
        reclaimed_bytes=reclaimed if apply else reclaimable,
        skip_reasons=tuple(skip_reasons),
        errors=tuple(errors),
        complete=measurement.complete and not errors,
    )


def reap_mirror_cache_roots(
    roots: tuple[Path, ...],
    *,
    apply: bool,
    cap_bytes: int,
    idle_ttl_seconds: int,
    pressure_by_root: Mapping[Path, tuple[int, int]] | None = None,
) -> tuple[MirrorReapResult, ...]:
    """Apply host limits across preferred and fallback cache roots."""

    unique_roots = tuple(dict.fromkeys(roots))
    results: list[MirrorReapResult] = []
    for root in unique_roots:
        if not root.exists() and not root.is_symlink():
            continue
        other_bytes = sum(
            measure_mirror_cache_root(other).physical_bytes
            for other in unique_roots
            if other != root
        )
        local_cap = 0 if cap_bytes == 0 else max(1, cap_bytes - other_bytes)
        pressure = (pressure_by_root or {}).get(root)
        results.append(
            reap_mirror_cache_root(
                root,
                apply=apply,
                cap_bytes=local_cap,
                idle_ttl_seconds=idle_ttl_seconds,
                available_bytes=pressure[0] if pressure is not None else None,
                target_available_bytes=pressure[1] if pressure is not None else None,
            )
        )
    return tuple(results)


def _decide_evictions(
    *,
    now: int,
    cap_bytes: int,
    idle_ttl_seconds: int,
    available_bytes: int | None,
    target_available_bytes: int | None,
    entries: tuple[MirrorCacheEntry, ...],
    root: Path,
) -> list[Mapping[str, Any]]:
    version = require_rust_binding("git_object_sharing_policy_wire_schema_version")
    if int(version()) != _POLICY_VERSION:
        raise RuntimeError("sase-core-rs mirror eviction policy wire is stale")
    binding = require_rust_binding("decide_git_mirror_eviction")
    request = {
        "schema_version": _POLICY_VERSION,
        "now": now,
        "cap_bytes": cap_bytes,
        "idle_ttl_seconds": idle_ttl_seconds,
        "available_bytes": available_bytes,
        "target_available_bytes": target_available_bytes,
        "entries": [
            {
                "key": entry.key,
                "physical_bytes": entry.physical_bytes,
                "exclusive_bytes": entry.exclusive_bytes,
                "last_used": entry.last_used,
                "busy": _key_is_busy(root, entry.key),
                "contained": entry.contained,
            }
            for entry in entries
        ],
    }
    result = binding(request)
    if not isinstance(result, dict) or result.get("schema_version") != _POLICY_VERSION:
        raise RuntimeError("sase-core-rs returned an invalid mirror eviction result")
    decisions = result.get("decisions")
    if not isinstance(decisions, list):
        raise RuntimeError("sase-core-rs returned no mirror eviction decisions")
    return decisions


def _validate_root(root: Path) -> str | None:
    try:
        info = root.lstat()
    except OSError as exc:
        return f"cannot inspect mirror cache root {root}: {type(exc).__name__}: {exc}"
    if root.is_symlink() or not root.is_dir():
        return f"mirror cache root is not a real directory: {root}"
    if info.st_uid != os.geteuid():
        return f"mirror cache root is not owned by this user: {root}"
    if info.st_mode & 0o777 != 0o700:
        return f"mirror cache root mode is not 0700: {root}"
    return None


def _discover_entries(root: Path) -> tuple[list[tuple[str, Path, bool]], list[str]]:
    root_real = root.resolve()
    entries: list[tuple[str, Path, bool]] = []
    diagnostics: list[str] = []
    stack = [root]
    while stack:
        directory = stack.pop()
        try:
            children = sorted(os.scandir(directory), key=lambda item: item.name)
        except OSError as exc:
            diagnostics.append(
                f"cannot list mirror cache directory {directory}: {type(exc).__name__}: {exc}"
            )
            continue
        for child in children:
            if child.name in {".locks", ".evicted"}:
                continue
            path = Path(child.path)
            if child.name.endswith(".git"):
                key = path.relative_to(root).as_posix()[:-4]
                try:
                    resolved = path.resolve(strict=False)
                    contained = (
                        not child.is_symlink()
                        and child.is_dir(follow_symlinks=False)
                        and (resolved == root_real or root_real in resolved.parents)
                    )
                except OSError:
                    contained = False
                entries.append((key, path, contained))
                continue
            try:
                if child.is_dir(follow_symlinks=False):
                    stack.append(path)
            except OSError as exc:
                diagnostics.append(
                    f"cannot inspect mirror cache entry {path}: {type(exc).__name__}: {exc}"
                )
    entries.sort(key=lambda item: item[0])
    return entries, diagnostics


def _measure_tree(
    root: Path,
    seen: set[tuple[int, int]],
) -> tuple[tuple[int, int], set[tuple[int, int]], list[str]]:
    physical = exclusive = 0
    diagnostics: list[str] = []
    stack = [root]
    while stack:
        path = stack.pop()
        try:
            info = path.lstat()
        except OSError as exc:
            diagnostics.append(
                f"cannot stat mirror path {path}: {type(exc).__name__}: {exc}"
            )
            continue
        inode = (info.st_dev, info.st_ino)
        if inode not in seen:
            seen.add(inode)
            blocks = int(getattr(info, "st_blocks", 0)) * 512
            physical += blocks
            if info.st_nlink == 1:
                exclusive += blocks
        if not path.is_symlink() and path.is_dir():
            try:
                with os.scandir(path) as listing:
                    stack.extend(Path(item.path) for item in listing)
            except OSError as exc:
                diagnostics.append(
                    f"cannot list mirror path {path}: {type(exc).__name__}: {exc}"
                )
    return (physical, exclusive), seen, diagnostics


def _last_used(mirror: Path) -> int | None:
    stamp = mirror / LAST_USED_STAMP
    try:
        if stamp.is_symlink():
            return None
        raw = stamp.read_text(encoding="utf-8").strip()
        value = int(float(raw))
        return max(0, value)
    except (OSError, ValueError, OverflowError):
        return None


def _key_is_busy(root: Path, key: str) -> bool:
    try:
        lock_path = _safe_lock_path(root, key, create=False)
        if lock_path.is_symlink():
            return True
        if not lock_path.exists():
            return False
        if not lock_path.is_file():
            return True
        with lock_path.open("a", encoding="utf-8") as handle:
            try:
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return True
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                return False
    except OSError:
        return True


@contextmanager
def _exclusive_key_lock(root: Path, key: str) -> Iterator[None]:
    lock_path = _safe_lock_path(root, key, create=True)
    with lock_path.open("a", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _safe_lock_path(root: Path, key: str, *, create: bool) -> Path:
    lock_path = lock_path_for_key(root, key)
    try:
        relative = lock_path.relative_to(root)
    except ValueError as exc:
        raise MirrorRootError(
            f"mirror lock path escapes its cache root: {lock_path}"
        ) from exc
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise MirrorRootError(f"mirror lock directory is a symlink: {current}")
        if create:
            current.mkdir(mode=0o700, exist_ok=True)
        if current.exists() and not current.is_dir():
            raise MirrorRootError(f"mirror lock parent is not a directory: {current}")
    resolved_root = root.resolve()
    resolved_parent = lock_path.parent.resolve(strict=False)
    if (
        resolved_parent != resolved_root
        and resolved_root not in resolved_parent.parents
    ):
        raise MirrorRootError(f"mirror lock path escapes its cache root: {lock_path}")
    if lock_path.is_symlink():
        raise MirrorRootError(f"mirror lock path is a symlink: {lock_path}")
    return lock_path


def _remove_contained_mirror(root: Path, mirror: Path) -> None:
    root_error = _validate_root(root)
    if root_error:
        raise MirrorRootError(root_error)
    if mirror.is_symlink() or not mirror.is_dir():
        raise MirrorRootError(f"mirror is not a real directory: {mirror}")
    root_real = root.resolve()
    mirror_real = mirror.resolve(strict=True)
    if root_real not in mirror_real.parents:
        raise MirrorRootError(f"mirror escapes its cache root: {mirror}")
    tombstones = root / ".evicted"
    if tombstones.is_symlink():
        raise MirrorRootError(f"mirror eviction directory is a symlink: {tombstones}")
    tombstones.mkdir(mode=0o700, exist_ok=True)
    if not tombstones.is_dir() or tombstones.resolve().parent != root_real:
        raise MirrorRootError(
            f"mirror eviction directory escapes its cache root: {tombstones}"
        )
    tombstone = tombstones / uuid.uuid4().hex
    os.rename(mirror, tombstone)
    try:
        shutil.rmtree(tombstone)
    except Exception:
        if not mirror.exists():
            os.rename(tombstone, mirror)
        raise
    try:
        tombstones.rmdir()
    except OSError:
        pass
    parent = mirror.parent
    while parent != root:
        try:
            parent.rmdir()
        except OSError:
            break
        parent = parent.parent


__all__ = [
    "MirrorCacheEntry",
    "MirrorCacheMeasurement",
    "MirrorReapResult",
    "measure_mirror_cache_root",
    "mirror_cache_roots",
    "reap_mirror_cache_root",
    "reap_mirror_cache_roots",
]
