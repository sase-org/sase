"""Lifecycle write mutations for durable relaunch bead holds."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterable

from sase.bead._relaunch_hold_store import (
    EDIT_HOLD_TTL_SECONDS,
    HOLD_PHASES,
    HoldPhase,
    LAUNCH_HOLD_TTL_SECONDS,
    RelaunchHoldRecord,
    RelaunchHoldTarget,
    SETTLE_HOLD_TTL_SECONDS,
    clean_str,
    clean_str_tuple,
    current_tui_identity,
    holds_dir,
    now_or,
    read_record,
    record_from_dict,
    remove_record,
    write_record,
)


def acquire_relaunch_bead_holds(
    operation_id: str,
    targets: Iterable[tuple[str, str]],
    *,
    phase: HoldPhase = "editing",
    ttl_seconds: float = EDIT_HOLD_TTL_SECONDS,
    now: float | None = None,
) -> bool:
    """Acquire ``editing`` holds for *targets* on *operation_id*.

    Merges with (and refreshes) existing targets on the same operation and
    deduplicates ``(project, bead_id)`` pairs. Returns ``False`` without
    writing when no bead targets apply. Never raises.
    """
    try:
        if phase not in HOLD_PHASES:
            return False
        moment = now_or(now)
        try:
            ttl = float(ttl_seconds)
        except (TypeError, ValueError):
            return False
        wanted: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for entry in targets or ():
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                continue
            project = clean_str(entry[0])
            bead_id = clean_str(entry[1])
            if project is None or bead_id is None:
                continue
            key = (project, bead_id)
            if key in seen:
                continue
            seen.add(key)
            wanted.append(key)
        if not wanted:
            return False
        operation = operation_id.strip() if isinstance(operation_id, str) else ""
        if not operation:
            return False
        existing = read_record(operation)
        pid, identity = current_tui_identity()
        by_key: dict[tuple[str, str], RelaunchHoldTarget] = {}
        if existing is not None:
            for target in existing.targets:
                by_key[(target.project, target.bead_id)] = target
            pid = existing.tui_pid
            identity = existing.tui_process_identity
            created_at = existing.created_at or moment
        else:
            created_at = moment
        expires_at = moment + ttl
        for project, bead_id in wanted:
            prior = by_key.get((project, bead_id))
            if prior is not None:
                if phase == "editing":
                    by_key[(project, bead_id)] = RelaunchHoldTarget(
                        project=project,
                        bead_id=bead_id,
                        phase=phase,
                        expires_at=expires_at,
                        launch_id=None,
                        launch_proc_ids=(),
                    )
                else:
                    by_key[(project, bead_id)] = RelaunchHoldTarget(
                        project=project,
                        bead_id=bead_id,
                        phase=phase,
                        expires_at=expires_at,
                        launch_id=prior.launch_id,
                        launch_proc_ids=prior.launch_proc_ids,
                    )
            else:
                by_key[(project, bead_id)] = RelaunchHoldTarget(
                    project=project,
                    bead_id=bead_id,
                    phase=phase,
                    expires_at=expires_at,
                    launch_id=None,
                    launch_proc_ids=(),
                )
        ordered = tuple(
            by_key[key] for key in sorted(by_key, key=lambda item: (item[0], item[1]))
        )
        record = RelaunchHoldRecord(
            operation_id=operation,
            tui_pid=pid,
            tui_process_identity=identity,
            created_at=created_at,
            updated_at=moment,
            targets=ordered,
        )
        return write_record(record)
    except Exception:  # noqa: BLE001 - holds never raise into TUI callers.
        return False


def transition_relaunch_holds_to_launching(
    operation_id: str,
    *,
    launch_id: str,
    bead_ids: Iterable[str] | None = None,
    ttl_seconds: float = LAUNCH_HOLD_TTL_SECONDS,
    now: float | None = None,
) -> bool:
    """Move ``editing`` targets to ``launching`` bound to *launch_id*."""
    try:
        clean_launch = clean_str(launch_id)
        if clean_launch is None:
            return False
        moment = now_or(now)
        try:
            ttl = float(ttl_seconds)
        except (TypeError, ValueError):
            return False
        wanted: set[str] | None = None
        if bead_ids is not None:
            wanted = {
                cleaned for item in bead_ids if (cleaned := clean_str(item)) is not None
            }
        record = read_record(operation_id)
        if record is None or not record.targets:
            return False
        changed = False
        updated: list[RelaunchHoldTarget] = []
        for target in record.targets:
            if target.phase != "editing":
                updated.append(target)
                continue
            if wanted is not None and target.bead_id not in wanted:
                updated.append(target)
                continue
            changed = True
            updated.append(
                RelaunchHoldTarget(
                    project=target.project,
                    bead_id=target.bead_id,
                    phase="launching",
                    expires_at=moment + ttl,
                    launch_id=clean_launch,
                    launch_proc_ids=target.launch_proc_ids,
                )
            )
        if not changed:
            return False
        return write_record(
            RelaunchHoldRecord(
                operation_id=record.operation_id,
                tui_pid=record.tui_pid,
                tui_process_identity=record.tui_process_identity,
                created_at=record.created_at,
                updated_at=moment,
                targets=tuple(updated),
            )
        )
    except Exception:  # noqa: BLE001 - holds never raise into TUI callers.
        return False


def attach_relaunch_hold_procs(
    operation_id: str,
    *,
    launch_id: str,
    proc_ids: Iterable[str],
    ttl_seconds: float = LAUNCH_HOLD_TTL_SECONDS,
    now: float | None = None,
) -> bool:
    """Attach durable launch proc IDs to ``launching`` targets."""
    try:
        clean_launch = clean_str(launch_id)
        if clean_launch is None:
            return False
        moment = now_or(now)
        try:
            ttl = float(ttl_seconds)
        except (TypeError, ValueError):
            return False
        wanted = clean_str_tuple(proc_ids)
        if not wanted:
            return False
        record = read_record(operation_id)
        if record is None or not record.targets:
            return False
        changed = False
        updated: list[RelaunchHoldTarget] = []
        for target in record.targets:
            if target.phase != "launching" or target.launch_id != clean_launch:
                updated.append(target)
                continue
            merged = tuple(dict.fromkeys((*target.launch_proc_ids, *wanted)))
            if merged == target.launch_proc_ids:
                updated.append(target)
                continue
            changed = True
            updated.append(
                RelaunchHoldTarget(
                    project=target.project,
                    bead_id=target.bead_id,
                    phase="launching",
                    expires_at=moment + ttl,
                    launch_id=target.launch_id,
                    launch_proc_ids=merged,
                )
            )
        if not changed:
            return False
        return write_record(
            RelaunchHoldRecord(
                operation_id=record.operation_id,
                tui_pid=record.tui_pid,
                tui_process_identity=record.tui_process_identity,
                created_at=record.created_at,
                updated_at=moment,
                targets=tuple(updated),
            )
        )
    except Exception:  # noqa: BLE001 - holds never raise into TUI callers.
        return False


def rename_relaunch_hold_proc_id(
    old_proc_id: str,
    new_proc_id: str,
    *,
    now: float | None = None,
) -> bool:
    """Swap a placeholder proc ID for its durable proc ID wherever held."""
    try:
        old = clean_str(old_proc_id)
        new = clean_str(new_proc_id)
        if old is None or new is None or old == new:
            return False
        moment = now_or(now)
        directory = holds_dir()
        try:
            entries = sorted(
                path
                for path in directory.iterdir()
                if path.is_file() and path.suffix == ".json"
            )
        except OSError:
            return False
        renamed = False
        for path in entries:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(raw, dict):
                continue
            record = record_from_dict(raw, path.stem)
            if record is None or not record.targets:
                continue
            updated: list[RelaunchHoldTarget] = []
            file_changed = False
            for target in record.targets:
                if old not in target.launch_proc_ids:
                    updated.append(target)
                    continue
                merged = tuple(
                    new if proc_id == old else proc_id
                    for proc_id in target.launch_proc_ids
                )
                merged = tuple(dict.fromkeys(merged))
                file_changed = True
                updated.append(
                    RelaunchHoldTarget(
                        project=target.project,
                        bead_id=target.bead_id,
                        phase=target.phase,
                        expires_at=target.expires_at,
                        launch_id=target.launch_id,
                        launch_proc_ids=merged,
                    )
                )
            if not file_changed:
                continue
            ok = write_record(
                RelaunchHoldRecord(
                    operation_id=record.operation_id,
                    tui_pid=record.tui_pid,
                    tui_process_identity=record.tui_process_identity,
                    created_at=record.created_at,
                    updated_at=moment,
                    targets=tuple(updated),
                )
            )
            renamed = renamed or ok
        return renamed
    except Exception:  # noqa: BLE001 - holds never raise into TUI callers.
        return False


def restore_relaunch_holds_to_editing(
    operation_id: str,
    *,
    launch_id: str | None = None,
    proc_ids: Iterable[str] = (),
    ttl_seconds: float = EDIT_HOLD_TTL_SECONDS,
    now: float | None = None,
) -> bool:
    """Move matching targets back to ``editing``, clearing launch binding."""
    try:
        moment = now_or(now)
        try:
            ttl = float(ttl_seconds)
        except (TypeError, ValueError):
            return False
        clean_launch = clean_str(launch_id) if launch_id is not None else None
        if launch_id is not None and clean_launch is None:
            return False
        wanted_procs = set(clean_str_tuple(proc_ids))
        record = read_record(operation_id)
        if record is None or not record.targets:
            return False
        changed = False
        updated: list[RelaunchHoldTarget] = []
        for target in record.targets:
            if target.phase not in ("launching", "settling"):
                updated.append(target)
                continue
            if clean_launch is not None and target.launch_id != clean_launch:
                updated.append(target)
                continue
            if wanted_procs and not (wanted_procs & set(target.launch_proc_ids)):
                # When only proc IDs are given, only targets carrying one
                # of them move back; a launch-less filter matches all.
                if clean_launch is None and not target.launch_proc_ids:
                    pass
                else:
                    updated.append(target)
                    continue
            changed = True
            updated.append(
                RelaunchHoldTarget(
                    project=target.project,
                    bead_id=target.bead_id,
                    phase="editing",
                    expires_at=moment + ttl,
                    launch_id=None,
                    launch_proc_ids=(),
                )
            )
        if not changed:
            return False
        return write_record(
            RelaunchHoldRecord(
                operation_id=record.operation_id,
                tui_pid=record.tui_pid,
                tui_process_identity=record.tui_process_identity,
                created_at=record.created_at,
                updated_at=moment,
                targets=tuple(updated),
            )
        )
    except Exception:  # noqa: BLE001 - holds never raise into TUI callers.
        return False


def settle_relaunch_holds_for_proc(
    proc_id: str,
    *,
    succeeded: bool,
    settle_ttl_seconds: float = SETTLE_HOLD_TTL_SECONDS,
    now: float | None = None,
) -> bool:
    """Settle or drop every ``launching`` target carrying *proc_id*."""
    try:
        clean_proc = clean_str(proc_id)
        if clean_proc is None:
            return False
        moment = now_or(now)
        try:
            ttl = float(settle_ttl_seconds)
        except (TypeError, ValueError):
            return False
        directory = holds_dir()
        try:
            entries = sorted(
                path
                for path in directory.iterdir()
                if path.is_file() and path.suffix == ".json"
            )
        except OSError:
            return False
        changed_any = False
        for path in entries:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(raw, dict):
                continue
            record = record_from_dict(raw, path.stem)
            if record is None or not record.targets:
                continue
            updated: list[RelaunchHoldTarget] = []
            file_changed = False
            for target in record.targets:
                if target.phase != "launching" or clean_proc not in set(
                    target.launch_proc_ids
                ):
                    updated.append(target)
                    continue
                file_changed = True
                if succeeded:
                    updated.append(
                        RelaunchHoldTarget(
                            project=target.project,
                            bead_id=target.bead_id,
                            phase="settling",
                            expires_at=moment + ttl,
                            launch_id=target.launch_id,
                            launch_proc_ids=target.launch_proc_ids,
                        )
                    )
                # A failed proc drops its target; never clobbers targets
                # already restored to "editing" (they do not reach here).
            if not file_changed:
                continue
            if not updated:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                changed_any = True
                continue
            ok = write_record(
                RelaunchHoldRecord(
                    operation_id=record.operation_id,
                    tui_pid=record.tui_pid,
                    tui_process_identity=record.tui_process_identity,
                    created_at=record.created_at,
                    updated_at=moment,
                    targets=tuple(updated),
                )
            )
            changed_any = changed_any or ok
        return changed_any
    except Exception:  # noqa: BLE001 - holds never raise into TUI callers.
        return False


def release_relaunch_holds(
    operation_id: str,
    *,
    phase_filter: Iterable[HoldPhase] | HoldPhase | None = None,
    bead_ids: Iterable[str] | None = None,
    launch_id: str | None = None,
    settle_ttl_seconds: float | None = None,
    now: float | None = None,
) -> bool:
    """Remove matching targets, or downgrade them to ``settling`` on cancel."""
    try:
        moment = now_or(now)
        phases: set[str] | None = None
        if phase_filter is not None:
            if isinstance(phase_filter, str):
                candidates: Iterable[object] = (phase_filter,)
            else:
                candidates = tuple(phase_filter)
            phases = {str(item) for item in candidates if str(item) in HOLD_PHASES}
            if not phases:
                return False
        wanted_beads: set[str] | None = None
        if bead_ids is not None:
            wanted_beads = set(clean_str_tuple(bead_ids))
            if not wanted_beads:
                return False
        clean_launch = clean_str(launch_id) if launch_id is not None else None
        if launch_id is not None and clean_launch is None:
            return False
        settle_ttl: float | None = None
        if settle_ttl_seconds is not None:
            try:
                settle_ttl = float(settle_ttl_seconds)
            except (TypeError, ValueError):
                return False
        record = read_record(operation_id)
        if record is None or not record.targets:
            return False
        updated: list[RelaunchHoldTarget] = []
        changed = False
        for target in record.targets:
            matches = True
            if phases is not None and target.phase not in phases:
                matches = False
            if wanted_beads is not None and target.bead_id not in wanted_beads:
                matches = False
            if clean_launch is not None and target.launch_id != clean_launch:
                matches = False
            if not matches:
                updated.append(target)
                continue
            changed = True
            if settle_ttl is not None:
                updated.append(
                    RelaunchHoldTarget(
                        project=target.project,
                        bead_id=target.bead_id,
                        phase="settling",
                        expires_at=moment + settle_ttl,
                        launch_id=target.launch_id,
                        launch_proc_ids=target.launch_proc_ids,
                    )
                )
            # Otherwise the target is removed.
        if not changed:
            return False
        if not updated:
            remove_record(record.operation_id)
            return True
        return write_record(
            RelaunchHoldRecord(
                operation_id=record.operation_id,
                tui_pid=record.tui_pid,
                tui_process_identity=record.tui_process_identity,
                created_at=record.created_at,
                updated_at=moment,
                targets=tuple(updated),
            )
        )
    except Exception:  # noqa: BLE001 - holds never raise into TUI callers.
        return False


def release_tui_relaunch_holds(
    *,
    tui_pid: int | None = None,
    tui_process_identity: str | None = None,
) -> bool:
    """Release this TUI's ``editing`` and proc-less ``launching`` holds."""
    try:
        pid = int(tui_pid) if tui_pid is not None else os.getpid()
        if isinstance(pid, bool) or pid <= 0:
            return False
        identity = tui_process_identity
        if identity is None:
            try:
                from sase.core.process_identity import process_identity_token

                identity = process_identity_token(pid)
            except Exception:  # noqa: BLE001 - hold metadata is best-effort.
                identity = ""
        if not isinstance(identity, str):
            identity = ""
        directory = holds_dir()
        try:
            entries = sorted(
                path
                for path in directory.iterdir()
                if path.is_file() and path.suffix == ".json"
            )
        except OSError:
            return False
        moment = time.time()
        changed_any = False
        for path in entries:
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(raw, dict):
                continue
            record = record_from_dict(raw, path.stem)
            if record is None or record.tui_pid != pid:
                continue
            if identity and record.tui_process_identity:
                if record.tui_process_identity != identity:
                    continue
            updated = [
                target
                for target in record.targets
                if not (
                    target.phase == "editing"
                    or (target.phase == "launching" and not target.launch_proc_ids)
                )
            ]
            if len(updated) == len(record.targets):
                continue
            changed_any = True
            if not updated:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                continue
            write_record(
                RelaunchHoldRecord(
                    operation_id=record.operation_id,
                    tui_pid=record.tui_pid,
                    tui_process_identity=record.tui_process_identity,
                    created_at=record.created_at,
                    updated_at=moment,
                    targets=tuple(updated),
                )
            )
        return changed_any
    except Exception:  # noqa: BLE001 - holds never raise into TUI callers.
        return False
