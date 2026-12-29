"""Stat-only filesystem probes for ACE auto-refresh surface tokens."""

from __future__ import annotations

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from sase.ace.patch.project_spec_path import (
    active_project_spec_filename,
    archive_project_spec_filename,
    legacy_active_project_spec_filename,
    legacy_archive_project_spec_filename,
)

from ._models import SurfaceToken, SurfaceTokenRoots, SurfaceTokenSnapshot

_ACE_REFRESH_PULSE_NAME = ".ace_refresh_pulse"
_AXE_ROOT_PID_FILES = (
    "pid",
    "orchestrator.pid",
)
_AXE_ROOT_IGNORED_FILES = frozenset({"status.json", "metrics.json"})
_AXE_LUMBERJACK_FILES = (
    "status.json",
    "metrics.json",
    "chop_timestamps.json",
    "pid",
)
_BEAD_FINGERPRINT_PART_PREFIX = "bead-store-fingerprint:"


@dataclass(frozen=True)
class _PathMeta:
    """One path's metadata-only fingerprint."""

    path: str
    exists: bool
    mtime_ns: int | None = None
    size: int | None = None
    kind: str = "content"


def live_surface_token_roots(*, beads_dir: Path | None = None) -> SurfaceTokenRoots:
    """Return the process's live ACE/proc token roots."""
    from sase.config.runner_limit_override import runner_limit_override_path
    from sase.core.agent_hold_facade import agent_hold_store_path
    from sase.axe.state import axe_state_dir
    from sase.core.agent_scan_facade import default_agent_artifact_index_path
    from sase.core.paths import sase_home, sase_projects_dir
    from sase.notifications.store import notifications_file_path
    from sase.procs.paths import proc_store_path
    from sase.service.paths import (
        service_dir,
        service_state_path,
        service_status_path,
    )

    try:
        from sase.core.tool_run import tool_run_store_path

        _tool_run_store = tool_run_store_path()
        _tool_run_wal = _tool_run_store.parent / f"{_tool_run_store.name}-wal"
    except Exception:
        _tool_run_store = None
        _tool_run_wal = None

    return SurfaceTokenRoots(
        projects_root=sase_projects_dir(),
        agent_index_path=default_agent_artifact_index_path(),
        runner_limit_override_path=runner_limit_override_path(),
        agent_hold_store_path=agent_hold_store_path(),
        runner_slot_token_path=sase_home() / "runner_slots.token",
        axe_root=axe_state_dir(),
        notifications_path=notifications_file_path(),
        procs_path=proc_store_path(),
        beads_dir=beads_dir,
        service_dir=service_dir(),
        service_state_path=service_state_path(),
        service_status_path=service_status_path(),
        tool_run_store_path=_tool_run_store,
        tool_run_wal_path=_tool_run_wal,
        reboot_paths=_reboot_paths(),
    )


def _reboot_paths() -> tuple[Path, ...]:
    from sase.agent.hijack.ledger import LEDGER_DIRNAME
    from sase.core.paths import sase_subdir
    from sase.reboot.store import RebootStore

    store = RebootStore()
    return store.path, store.seen_path, sase_subdir(LEDGER_DIRNAME)


def probe_reboot_token(paths: tuple[Path, ...] | None = None) -> SurfaceToken:
    """Atomic ledger replacements change the directory even on a settled boot."""
    parts: list[_PathMeta] = []
    ok = True
    for path in _reboot_paths() if paths is None else paths:
        ok = _extend_stat(parts, path, ok=ok)
    return _token("reboot", parts, ok=ok)


def probe_tool_runs_token(
    store_path: Path | None = None,
    wal_path: Path | None = None,
) -> SurfaceToken:
    """Stat-only token for the ToolRun ledger (never opens SQLite).

    Stats ``runs.sqlite`` and ``runs.sqlite-wal``. Rides the existing 10 s
    auto-refresh; a quiet tick opens no ToolRun file.
    """

    if store_path is None or wal_path is None:
        try:
            from sase.core.tool_run import tool_run_store_path

            resolved_store = tool_run_store_path()
            resolved_wal = resolved_store.parent / f"{resolved_store.name}-wal"
        except Exception:
            return SurfaceToken(surface="tool_runs", parts=(), indeterminate=True)
        store_path = store_path if store_path is not None else resolved_store
        wal_path = wal_path if wal_path is not None else resolved_wal
    parts: list[_PathMeta] = []
    ok = True
    ok = _extend_stat(parts, store_path, ok=ok)
    ok = _extend_stat(parts, wal_path, ok=ok)
    return _token("tool_runs", parts, ok=ok)


def probe_surface_tokens(
    roots: SurfaceTokenRoots | None = None,
) -> SurfaceTokenSnapshot:
    """Collect one token per surface without opening file contents."""
    resolved = live_surface_token_roots() if roots is None else roots
    return SurfaceTokenSnapshot(
        agents=_probe_agents_token(
            resolved.projects_root,
            agent_index_path=resolved.agent_index_path,
        ),
        axe=_probe_axe_token(
            resolved.axe_root,
            service_paths=(
                resolved.service_dir,
                resolved.service_state_path,
                resolved.service_status_path,
                # Background commands are oneshot rows in the proc store.
                resolved.procs_path,
            ),
        ),
        notifications=_probe_notifications_token(resolved.notifications_path),
        patches=_probe_patches_token(
            resolved.projects_root,
            beads_dir=resolved.beads_dir,
        ),
        procs=probe_procs_token(resolved.procs_path),
        reboot=probe_reboot_token(resolved.reboot_paths),
        tool_runs=probe_tool_runs_token(
            resolved.tool_run_store_path,
            resolved.tool_run_wal_path,
        ),
        runner_capacity=probe_runner_capacity_token(
            resolved.runner_slot_token_path,
            resolved.runner_limit_override_path,
            resolved.agent_hold_store_path,
        ),
    )


def probe_runner_capacity_token(
    runner_slot_token_path: Path | None = None,
    runner_limit_override_path: Path | None = None,
    agent_hold_store_path: Path | None = None,
) -> SurfaceToken:
    """Stat-only token for capacity reports, separate from the Agents roster."""
    parts: list[_PathMeta] = []
    ok = True
    if runner_slot_token_path is not None:
        ok = _extend_stat(parts, runner_slot_token_path, ok=ok)
    if runner_limit_override_path is not None:
        ok = _extend_stat(parts, runner_limit_override_path, ok=ok)
    if agent_hold_store_path is not None:
        ok = _extend_stat(parts, agent_hold_store_path, ok=ok)
    return _token("runner_capacity", parts, ok=ok)


def _probe_agents_token(
    projects_root: Path,
    *,
    agent_index_path: Path | None = None,
) -> SurfaceToken:
    """Token project membership, artifacts roots, and refresh pulses.

    Stats ``agent_artifact_index.sqlite`` and ``agent_artifact_index.sqlite-wal``
    the same way :func:`probe_tool_runs_token` stats both ledger files.
    """
    collected, children, ok = _open_membership(projects_root)
    if agent_index_path is not None:
        ok = _extend_stat(collected, agent_index_path, ok=ok, kind="index")
        ok = _extend_stat(
            collected,
            agent_index_path.parent / f"{agent_index_path.name}-wal",
            ok=ok,
            kind="index",
        )
    if children is None:
        return _token("agents", collected, ok=False)
    for entry in children:
        is_dir = _dir_entry_is_dir(entry)
        if is_dir is None:
            ok = False
            continue
        if not is_dir:
            continue
        artifacts = Path(entry.path) / "artifacts"
        ok = _extend_stat(collected, artifacts, ok=ok, kind="artifacts")
        ok = _extend_stat(
            collected,
            artifacts / _ACE_REFRESH_PULSE_NAME,
            ok=ok,
            kind="pulse",
        )
    return _token("agents", collected, ok=ok)


def _probe_axe_token(
    axe_root: Path,
    *,
    service_paths: tuple[Path | None, ...] = (),
) -> SurfaceToken:
    """Token axe/lumberjack membership plus bounded status files.

    Service host files (``status.json`` / ``state.json``) and the proc store
    (which holds the oneshot rows behind ``!`` commands) are stat-only; an
    absent service directory is a stable, determinate token. Root
    ``status.json`` / ``metrics.json`` are omitted: the collector reads
    service host state and per-lumberjack files, not those unused
    scheduler leftovers.
    """
    collected, _axe_children, ok = _open_membership(axe_root)
    collected = [
        part
        for part in collected
        if Path(part.path).name not in _AXE_ROOT_IGNORED_FILES
    ]
    if _axe_children is None:
        return _token("axe", collected, ok=False)
    for name in _AXE_ROOT_PID_FILES:
        ok = _extend_stat(collected, axe_root / name, ok=ok, kind="pid")
    ok = _extend_stat(
        collected,
        axe_root / "logs" / "output.log",
        ok=ok,
        kind="log",
    )
    for service_path in service_paths:
        if service_path is not None:
            ok = _extend_stat(collected, service_path, ok=ok, kind="service")
    lumberjacks_root = axe_root / "lumberjacks"
    lumberjack_parts, lumberjacks, lumberjacks_ok = _open_membership(lumberjacks_root)
    collected.extend(lumberjack_parts)
    ok = ok and lumberjacks_ok
    if lumberjacks is None:
        return _token("axe", collected, ok=False)
    for entry in lumberjacks:
        is_dir = _dir_entry_is_dir(entry)
        if is_dir is None:
            ok = False
            continue
        if not is_dir:
            continue
        lumberjack_dir = Path(entry.path)
        for name in _AXE_LUMBERJACK_FILES:
            ok = _extend_stat(
                collected,
                lumberjack_dir / name,
                ok=ok,
                kind=_axe_lumberjack_file_kind(name),
            )
        ok = _extend_stat(
            collected,
            lumberjack_dir / "logs" / "output.log",
            ok=ok,
            kind="log",
        )
    return _token("axe", collected, ok=ok)


def _axe_lumberjack_file_kind(name: str) -> str:
    if name == "pid":
        return "pid"
    if name == "status.json":
        return "status"
    return "metrics"


def _probe_notifications_token(notifications_path: Path) -> SurfaceToken:
    """Token the canonical notifications JSONL file."""
    parts: list[_PathMeta] = []
    ok = _extend_stat(parts, notifications_path, ok=True)
    return _token("notifications", parts, ok=ok)


def _probe_patches_token(
    projects_root: Path,
    *,
    beads_dir: Path | None = None,
) -> SurfaceToken:
    """Token project specs/archives plus compact bead-store metadata."""
    collected, children, ok = _open_membership(projects_root)
    if children is None:
        return _token("patches", collected, ok=False)
    for entry in children:
        is_dir = _dir_entry_is_dir(entry)
        if is_dir is None:
            ok = False
            continue
        if not is_dir:
            continue
        project_dir = Path(entry.path)
        for filename in _project_spec_filenames(entry.name):
            ok = _extend_stat(collected, project_dir / filename, ok=ok)
    if beads_dir is not None:
        ok = _extend_stat(collected, beads_dir, ok=ok)
        ok = _extend_bead_fingerprint(collected, beads_dir, ok=ok)
    return _token("patches", collected, ok=ok)


def _extend_bead_fingerprint(
    collected: list[_PathMeta], beads_dir: Path, *, ok: bool
) -> bool:
    """Append the exact store fingerprint part without opening the store.

    The fingerprint (sase-1h8.5) stays valid once ``projection-off`` stops
    rewriting ``issues.jsonl``. Cores that predate the binding keep the old
    projection-file stats until the pin bump removes this fallback. A store
    that cannot be fingerprinted marks the token indeterminate so callers
    fail open and treat the surface as dirty.
    """
    try:
        from sase.core.bead_read_facade import store_fingerprint

        fingerprint = store_fingerprint(beads_dir)
    except Exception:
        fingerprint = None
    if fingerprint is not None:
        collected.append(
            _PathMeta(
                path=f"{_BEAD_FINGERPRINT_PART_PREFIX}{fingerprint.token}",
                exists=True,
            )
        )
        return ok
    projection_ok = True
    for relative in (Path("issues.jsonl"), Path("events") / "manifest.json"):
        meta, meta_ok = _stat_path(beads_dir / relative)
        collected.append(meta)
        projection_ok = projection_ok and meta_ok
    return ok and projection_ok


def probe_procs_token(procs_path: Path) -> SurfaceToken:
    """Token the canonical durable proc store."""
    parts: list[_PathMeta] = []
    ok = _extend_stat(parts, procs_path, ok=True)
    return _token("procs", parts, ok=ok)


def _token(surface: str, parts: Iterable[_PathMeta], *, ok: bool) -> SurfaceToken:
    metas = tuple(parts)
    return SurfaceToken(
        surface=surface,
        parts=tuple(
            (part.path, part.exists, part.mtime_ns, part.size) for part in metas
        ),
        indeterminate=not ok,
        part_kinds=tuple(part.kind for part in metas),
    )


def _with_kind(meta: _PathMeta, kind: str) -> _PathMeta:
    if meta.kind == kind:
        return meta
    return _PathMeta(
        path=meta.path,
        exists=meta.exists,
        mtime_ns=meta.mtime_ns,
        size=meta.size,
        kind=kind,
    )


def _stat_path(path: Path) -> tuple[_PathMeta, bool]:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return _PathMeta(path=str(path), exists=False), True
    except OSError:
        return _PathMeta(path=str(path), exists=False), False
    return (
        _PathMeta(
            path=str(path),
            exists=True,
            mtime_ns=stat.st_mtime_ns,
            size=stat.st_size,
        ),
        True,
    )


def _stat_dir_entry(entry: os.DirEntry[str]) -> tuple[_PathMeta, bool]:
    try:
        stat = entry.stat(follow_symlinks=False)
    except FileNotFoundError:
        return _PathMeta(path=entry.path, exists=False), True
    except OSError:
        return _PathMeta(path=entry.path, exists=False), False
    return (
        _PathMeta(
            path=entry.path,
            exists=True,
            mtime_ns=stat.st_mtime_ns,
            size=stat.st_size,
        ),
        True,
    )


def _extend_stat(
    parts: list[_PathMeta],
    path: Path,
    *,
    ok: bool,
    kind: str = "content",
) -> bool:
    meta, meta_ok = _stat_path(path)
    parts.append(_with_kind(meta, kind))
    return ok and meta_ok


def _open_membership(
    path: Path,
) -> tuple[list[_PathMeta], tuple[os.DirEntry[str], ...] | None, bool]:
    """Return membership parts, child entries, and whether the probe is determinate.

    *children* is ``None`` when the directory could not be listed. An absent
    path yields an empty child tuple so later creation remains observable
    through the parent metadata.
    """
    parent, parent_ok = _stat_path(path)
    parent = _with_kind(parent, "membership")
    if not parent_ok:
        return [parent], None, False
    if not parent.exists:
        return [parent], (), True
    children, children_ok = _scandir_sorted(path)
    if not children_ok or children is None:
        return [parent], None, False
    parts = [parent]
    ok = True
    for entry in children:
        meta, meta_ok = _stat_dir_entry(entry)
        parts.append(_with_kind(meta, "membership"))
        if not meta_ok:
            ok = False
    return parts, children, ok


def _scandir_sorted(path: Path) -> tuple[tuple[os.DirEntry[str], ...] | None, bool]:
    try:
        with os.scandir(path) as iterator:
            children = tuple(sorted(iterator, key=lambda entry: entry.name))
    except FileNotFoundError:
        return (), True
    except OSError:
        return None, False
    return children, True


def _dir_entry_is_dir(entry: os.DirEntry[str]) -> bool | None:
    try:
        return entry.is_dir(follow_symlinks=False)
    except OSError:
        return None


def _project_spec_filenames(project_name: str) -> tuple[str, ...]:
    return (
        active_project_spec_filename(project_name),
        archive_project_spec_filename(project_name),
        legacy_active_project_spec_filename(project_name),
        legacy_archive_project_spec_filename(project_name),
    )


__all__ = [
    "live_surface_token_roots",
    "probe_procs_token",
    "probe_reboot_token",
    "probe_runner_capacity_token",
    "probe_surface_tokens",
    "probe_tool_runs_token",
]
