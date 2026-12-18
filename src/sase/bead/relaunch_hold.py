"""Durable lock-free relaunch bead holds for `,x` / `,X` / `w` flows.

Active relaunch holds mark beads as user-owned while a kill-and-edit
relaunch is in flight, so the shared Rust stranded-work and zombie-plan
classifiers report them as ``owned`` (``reason="relaunch"``) instead of
firing false-positive stranded alerts.

One atomic JSON file per :class:`RelaunchOperation` lives under
``sase_home() / "relaunch_bead_holds"``. Files are written via a sibling
temporary file plus :func:`os.replace` and removed via
:meth:`Path.unlink(missing_ok=True)`, so concurrent TUI and chop readers
never observe a partial write and never block each other.
"""

from __future__ import annotations

import json
import os
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

RELAUNCH_HOLD_SCHEMA_VERSION = 1
EDIT_HOLD_TTL_SECONDS = 1800.0
LAUNCH_HOLD_TTL_SECONDS = 300.0
SETTLE_HOLD_TTL_SECONDS = 90.0
CANCEL_GRACE_TTL_SECONDS = 120.0

HoldPhase = Literal["editing", "launching", "settling"]
_HOLD_PHASES = ("editing", "launching", "settling")
_HOLD_DIRNAME = "relaunch_bead_holds"


@dataclass(frozen=True, slots=True)
class RelaunchHoldTarget:
    """One bead held by a relaunch operation."""

    project: str
    bead_id: str
    phase: HoldPhase = "editing"
    expires_at: float = 0.0
    launch_id: str | None = None
    launch_proc_ids: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RelaunchHoldRecord:
    """One operation's durable hold file."""

    operation_id: str
    tui_pid: int
    tui_process_identity: str = ""
    created_at: float = 0.0
    updated_at: float = 0.0
    targets: tuple[RelaunchHoldTarget, ...] = ()
    schema_version: int = RELAUNCH_HOLD_SCHEMA_VERSION


def _holds_dir() -> Path:
    from sase.core.paths import sase_home

    return sase_home() / _HOLD_DIRNAME


def _hold_path(operation_id: str) -> Path | None:
    if not isinstance(operation_id, str) or not operation_id.strip():
        return None
    candidate = operation_id.strip()
    if (
        candidate in {".", ".."}
        or "/" in candidate
        or "\\" in candidate
        or "\x00" in candidate
        or candidate.startswith(".")
    ):
        return None
    return _holds_dir() / f"{candidate}.json"


def _now_or(moment: float | None) -> float:
    return float(moment) if moment is not None else time.time()


def _clean_str(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _clean_str_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, Iterable) or isinstance(value, (str, bytes, dict)):
        return ()
    cleaned: list[str] = []
    try:
        for item in value:
            text = _clean_str(item)
            if text is not None and text not in cleaned:
                cleaned.append(text)
    except Exception:  # noqa: BLE001 - malformed iterables are ignored.
        return ()
    return tuple(cleaned)


def _target_from_dict(raw: object) -> RelaunchHoldTarget | None:
    if not isinstance(raw, dict):
        return None
    project = _clean_str(raw.get("project"))
    bead_id = _clean_str(raw.get("bead_id"))
    if project is None or bead_id is None:
        return None
    phase = raw.get("phase")
    if phase not in _HOLD_PHASES:
        return None
    try:
        expires_at = float(raw.get("expires_at", 0.0))
    except (TypeError, ValueError):
        return None
    launch_id = _clean_str(raw.get("launch_id"))
    proc_ids = _clean_str_tuple(raw.get("launch_proc_ids"))
    return RelaunchHoldTarget(
        project=project,
        bead_id=bead_id,
        phase=phase,  # type: ignore[arg-type]
        expires_at=expires_at,
        launch_id=launch_id,
        launch_proc_ids=proc_ids,
    )


def _target_to_dict(target: RelaunchHoldTarget) -> dict[str, Any]:
    return {
        "project": target.project,
        "bead_id": target.bead_id,
        "phase": target.phase,
        "expires_at": float(target.expires_at),
        "launch_id": target.launch_id,
        "launch_proc_ids": list(target.launch_proc_ids),
    }


def _record_from_dict(raw: object, operation_id: str) -> RelaunchHoldRecord | None:
    if not isinstance(raw, dict):
        return None
    try:
        tui_pid = int(raw.get("tui_pid", 0))
    except (TypeError, ValueError):
        return None
    if isinstance(tui_pid, bool) or tui_pid <= 0:
        return None
    identity = raw.get("tui_process_identity")
    try:
        created_at = float(raw.get("created_at", 0.0))
    except (TypeError, ValueError):
        created_at = 0.0
    try:
        updated_at = float(raw.get("updated_at", 0.0))
    except (TypeError, ValueError):
        updated_at = 0.0
    raw_targets = raw.get("targets")
    targets: list[RelaunchHoldTarget] = []
    if isinstance(raw_targets, list):
        for entry in raw_targets:
            parsed = _target_from_dict(entry)
            if parsed is not None:
                targets.append(parsed)
    try:
        schema_version = int(raw.get("schema_version", RELAUNCH_HOLD_SCHEMA_VERSION))
    except (TypeError, ValueError):
        schema_version = RELAUNCH_HOLD_SCHEMA_VERSION
    return RelaunchHoldRecord(
        operation_id=operation_id,
        tui_pid=tui_pid,
        tui_process_identity=identity if isinstance(identity, str) else "",
        created_at=created_at,
        updated_at=updated_at,
        targets=tuple(targets),
        schema_version=schema_version,
    )


def _record_to_dict(record: RelaunchHoldRecord) -> dict[str, Any]:
    return {
        "schema_version": int(record.schema_version),
        "operation_id": record.operation_id,
        "tui_pid": int(record.tui_pid),
        "tui_process_identity": record.tui_process_identity,
        "created_at": float(record.created_at),
        "updated_at": float(record.updated_at),
        "targets": [_target_to_dict(target) for target in record.targets],
    }


def _read_record(operation_id: str) -> RelaunchHoldRecord | None:
    path = _hold_path(operation_id)
    if path is None:
        return None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    return _record_from_dict(raw, operation_id.strip())


def _write_record(record: RelaunchHoldRecord) -> bool:
    path = _hold_path(record.operation_id)
    if path is None:
        return False
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
        try:
            with open(tmp_path, "w", encoding="utf-8") as stream:
                json.dump(_record_to_dict(record), stream, sort_keys=True)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_path, path)
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
    except OSError:
        return False
    return True


def _remove_record(operation_id: str) -> None:
    path = _hold_path(operation_id)
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _current_tui_identity() -> tuple[int, str]:
    pid = os.getpid()
    try:
        from sase.core.process_identity import process_identity_token

        identity = process_identity_token(pid)
    except Exception:  # noqa: BLE001 - hold metadata is best-effort.
        identity = ""
    return pid, identity if isinstance(identity, str) else ""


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
        if phase not in _HOLD_PHASES:
            return False
        moment = _now_or(now)
        try:
            ttl = float(ttl_seconds)
        except (TypeError, ValueError):
            return False
        wanted: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()
        for entry in targets or ():
            if not isinstance(entry, (list, tuple)) or len(entry) != 2:
                continue
            project = _clean_str(entry[0])
            bead_id = _clean_str(entry[1])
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
        existing = _read_record(operation)
        pid, identity = _current_tui_identity()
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
        return _write_record(record)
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
        clean_launch = _clean_str(launch_id)
        if clean_launch is None:
            return False
        moment = _now_or(now)
        try:
            ttl = float(ttl_seconds)
        except (TypeError, ValueError):
            return False
        wanted: set[str] | None = None
        if bead_ids is not None:
            wanted = {
                cleaned
                for item in bead_ids
                if (cleaned := _clean_str(item)) is not None
            }
        record = _read_record(operation_id)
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
        return _write_record(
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
        clean_launch = _clean_str(launch_id)
        if clean_launch is None:
            return False
        moment = _now_or(now)
        try:
            ttl = float(ttl_seconds)
        except (TypeError, ValueError):
            return False
        wanted = _clean_str_tuple(proc_ids)
        if not wanted:
            return False
        record = _read_record(operation_id)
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
        return _write_record(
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
        old = _clean_str(old_proc_id)
        new = _clean_str(new_proc_id)
        if old is None or new is None or old == new:
            return False
        moment = _now_or(now)
        directory = _holds_dir()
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
            record = _record_from_dict(raw, path.stem)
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
            ok = _write_record(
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
        moment = _now_or(now)
        try:
            ttl = float(ttl_seconds)
        except (TypeError, ValueError):
            return False
        clean_launch = _clean_str(launch_id) if launch_id is not None else None
        if launch_id is not None and clean_launch is None:
            return False
        wanted_procs = set(_clean_str_tuple(proc_ids))
        record = _read_record(operation_id)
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
        return _write_record(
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
        clean_proc = _clean_str(proc_id)
        if clean_proc is None:
            return False
        moment = _now_or(now)
        try:
            ttl = float(settle_ttl_seconds)
        except (TypeError, ValueError):
            return False
        directory = _holds_dir()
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
            record = _record_from_dict(raw, path.stem)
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
            ok = _write_record(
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
        moment = _now_or(now)
        phases: set[str] | None = None
        if phase_filter is not None:
            if isinstance(phase_filter, str):
                candidates: Iterable[object] = (phase_filter,)
            else:
                candidates = tuple(phase_filter)
            phases = {str(item) for item in candidates if str(item) in _HOLD_PHASES}
            if not phases:
                return False
        wanted_beads: set[str] | None = None
        if bead_ids is not None:
            wanted_beads = set(_clean_str_tuple(bead_ids))
            if not wanted_beads:
                return False
        clean_launch = _clean_str(launch_id) if launch_id is not None else None
        if launch_id is not None and clean_launch is None:
            return False
        settle_ttl: float | None = None
        if settle_ttl_seconds is not None:
            try:
                settle_ttl = float(settle_ttl_seconds)
            except (TypeError, ValueError):
                return False
        record = _read_record(operation_id)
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
            _remove_record(record.operation_id)
            return True
        return _write_record(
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
        directory = _holds_dir()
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
            record = _record_from_dict(raw, path.stem)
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
            _write_record(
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


def _proc_finished_epoch(proc: object) -> float | None:
    finished_at = getattr(proc, "finished_at", None)
    if isinstance(finished_at, bool) or finished_at is None:
        return None
    if isinstance(finished_at, (int, float)):
        try:
            value = float(finished_at)
        except (TypeError, ValueError):
            return None
        import math

        return value if math.isfinite(value) else None
    if isinstance(finished_at, str):
        text = finished_at.strip()
        if not text:
            return None
        try:
            return float(text)
        except ValueError:
            pass
        try:
            from sase.core.time import parse_local

            parsed = parse_local(text)
        except Exception:  # noqa: BLE001 - timestamp parsing is best-effort.
            return None
        if parsed is None:
            return None
        try:
            return parsed.timestamp()
        except (OverflowError, OSError, ValueError):
            return None
    return None


def _launching_target_active(
    *,
    target: RelaunchHoldTarget,
    moment: float,
    snapshot: object | None,
) -> bool:
    if moment >= target.expires_at:
        return False
    if not target.launch_proc_ids:
        return False
    try:
        from sase.procs.models import ACTIVE_PROC_STATUSES
        from sase.procs.store import get_proc
    except Exception:  # noqa: BLE001 - missing store reads as inactive.
        return False
    active = False
    completed_until: float | None = None
    for proc_id in target.launch_proc_ids:
        try:
            proc = get_proc(proc_id, snapshot=snapshot)  # type: ignore[arg-type]
        except Exception:  # noqa: BLE001 - one bad proc never blocks pruning.
            proc = None
        if proc is None:
            continue
        status = str(getattr(proc, "status", "") or "")
        if status in ACTIVE_PROC_STATUSES:
            active = True
            break
        if status == "success":
            finished = _proc_finished_epoch(proc)
            if finished is None:
                completed_until = (
                    target.expires_at
                    if completed_until is None
                    else max(completed_until, target.expires_at)
                )
            else:
                candidate = min(target.expires_at, finished + SETTLE_HOLD_TTL_SECONDS)
                completed_until = (
                    candidate
                    if completed_until is None
                    else max(completed_until, candidate)
                )
            continue
        # Terminal error/killed (or unknown) procs never hold a bead.
    if active:
        return True
    if completed_until is not None:
        return moment < completed_until
    return False


def _target_active(
    *,
    record: RelaunchHoldRecord,
    target: RelaunchHoldTarget,
    moment: float,
    snapshot: object | None,
    snapshot_loaded: bool,
) -> bool:
    del snapshot_loaded  # Resolved lazily only for proc-backed targets.
    if target.phase == "settling":
        return moment < target.expires_at
    if target.phase not in ("editing", "launching"):
        return False
    if target.phase == "launching" and target.launch_proc_ids:
        return _launching_target_active(target=target, moment=moment, snapshot=snapshot)
    if moment >= target.expires_at:
        return False
    try:
        from sase.agent.process_tree import process_is_running
        from sase.core.process_identity import process_identity_matches
    except Exception:  # noqa: BLE001 - missing liveness reads as inactive.
        return False
    try:
        if not process_is_running(record.tui_pid):
            return False
        return bool(
            process_identity_matches(record.tui_pid, record.tui_process_identity)
        )
    except Exception:  # noqa: BLE001 - liveness failures fail open to inactive.
        return False


def active_relaunch_held_beads(
    project: str,
    *,
    now: float | None = None,
    prune: bool = True,
) -> frozenset[str]:
    """Return bead IDs with an active relaunch hold in *project*.

    Readers call this once per snapshot; files whose targets are all
    inactive (or unreadable) are unlinked when *prune* is true. Never
    raises: store or proc failures read as no holds.
    """
    try:
        clean_project = _clean_str(project)
        if clean_project is None:
            return frozenset()
        moment = _now_or(now)
        directory = _holds_dir()
        try:
            entries = [
                path
                for path in directory.iterdir()
                if path.is_file() and path.suffix == ".json"
            ]
        except OSError:
            return frozenset()
        if not entries:
            return frozenset()
        # Zero JSON parsing fast path is handled by the empty-directory
        # check above; any present file needs a liveness read.
        held: set[str] = set()
        snapshot: object | None = None
        snapshot_loaded = False
        for path in sorted(entries):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                if prune:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                continue
            if not isinstance(raw, dict):
                if prune:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                continue
            record = _record_from_dict(raw, path.stem)
            if record is None or not record.targets:
                if prune:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError:
                        pass
                continue
            # Load the proc snapshot once, only when a proc-backed
            # launching target needs it.
            needs_snapshot = any(
                target.phase == "launching" and target.launch_proc_ids
                for target in record.targets
            )
            if needs_snapshot and not snapshot_loaded:
                try:
                    from sase.procs.store import read_proc_snapshot

                    snapshot = read_proc_snapshot()
                except Exception:  # noqa: BLE001 - store failure reads empty.
                    snapshot = None
                snapshot_loaded = True
            any_active = False
            for target in record.targets:
                if not _target_active(
                    record=record,
                    target=target,
                    moment=moment,
                    snapshot=snapshot,
                    snapshot_loaded=snapshot_loaded,
                ):
                    continue
                any_active = True
                if target.project == clean_project:
                    held.add(target.bead_id)
            if prune and not any_active:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
        return frozenset(held)
    except Exception:  # noqa: BLE001 - collectors treat failures as no holds.
        return frozenset()


def extract_relaunch_bead_ids_from_prompt(prompt: str) -> frozenset[str]:
    """Extract bead IDs referenced by relaunchable prompt directives."""
    try:
        if not isinstance(prompt, str) or not prompt.strip():
            return frozenset()
        from sase.macro._prompt_segments import split_prompt_segments
        from sase.macro.directives import extract_prompt_directives

        found: set[str] = set()
        try:
            segments, _separators = split_prompt_segments(prompt)
        except Exception:  # noqa: BLE001 - segment failures read as no beads.
            segments = [prompt]
        for segment in segments:
            if not isinstance(segment, str) or "%" not in segment:
                continue
            try:
                _cleaned, directives = extract_prompt_directives(segment)
            except Exception:  # noqa: BLE001 - bad directives read as no beads.
                continue
            bead_id = getattr(directives, "bead_id", None)
            if isinstance(bead_id, str) and bead_id.strip():
                found.add(bead_id.strip())
            name = getattr(directives, "name", None)
            if isinstance(name, str) and name.strip():
                try:
                    from sase.agent.bead_display import (
                        derive_agent_bead_id_from_name,
                    )

                    derived = derive_agent_bead_id_from_name(name.strip())
                except Exception:  # noqa: BLE001 - derivation is best-effort.
                    derived = None
                if derived:
                    found.add(derived)
        return frozenset(found)
    except Exception:  # noqa: BLE001 - extraction never raises into callers.
        return frozenset()


def relaunch_hold_targets_for_prompts(
    project_file: str,
    prompts: Iterable[str],
) -> tuple[tuple[str, str], ...]:
    """Derive every ``(project, bead_id)`` target named by *prompts*."""
    try:
        if not isinstance(project_file, str) or not project_file.strip():
            return ()
        project = Path(project_file).expanduser().parent.name.strip()
        if not project:
            return ()
        targets = {
            (project, bead_id)
            for prompt in prompts
            if isinstance(prompt, str)
            for bead_id in extract_relaunch_bead_ids_from_prompt(prompt)
        }
        return tuple(sorted(targets))
    except Exception:  # noqa: BLE001 - target extraction never raises.
        return ()


def relaunch_hold_target_for_agent(
    agent: object, prepared_prompt: str | None = None
) -> tuple[str, str] | None:
    """Derive the ``(project, bead_id)`` hold target for *agent*."""
    try:
        project_file = getattr(agent, "project_file", None)
        if not isinstance(project_file, str) or not project_file.strip():
            return None
        project = Path(project_file).parent.name.strip()
        if not project:
            return None
        phase_bead_id = getattr(agent, "phase_bead_id", None)
        if isinstance(phase_bead_id, str) and phase_bead_id.strip():
            return (project, phase_bead_id.strip())
        if isinstance(prepared_prompt, str) and prepared_prompt.strip():
            prompt_beads = extract_relaunch_bead_ids_from_prompt(prepared_prompt)
            if len(prompt_beads) == 1:
                return (project, next(iter(prompt_beads)))
        for attr in ("presented_agent_name", "agent_name", "agent_session"):
            candidate = getattr(agent, attr, None)
            if isinstance(candidate, str) and candidate.strip():
                try:
                    from sase.agent.bead_display import (
                        derive_agent_bead_id_from_name,
                    )

                    derived = derive_agent_bead_id_from_name(candidate.strip())
                except Exception:  # noqa: BLE001 - derivation is best-effort.
                    derived = None
                if derived:
                    return (project, derived)
        return None
    except Exception:  # noqa: BLE001 - target derivation never raises.
        return None


__all__ = [
    "CANCEL_GRACE_TTL_SECONDS",
    "EDIT_HOLD_TTL_SECONDS",
    "LAUNCH_HOLD_TTL_SECONDS",
    "RELAUNCH_HOLD_SCHEMA_VERSION",
    "SETTLE_HOLD_TTL_SECONDS",
    "RelaunchHoldRecord",
    "RelaunchHoldTarget",
    "acquire_relaunch_bead_holds",
    "active_relaunch_held_beads",
    "attach_relaunch_hold_procs",
    "extract_relaunch_bead_ids_from_prompt",
    "release_relaunch_holds",
    "release_tui_relaunch_holds",
    "relaunch_hold_target_for_agent",
    "relaunch_hold_targets_for_prompts",
    "rename_relaunch_hold_proc_id",
    "restore_relaunch_holds_to_editing",
    "settle_relaunch_holds_for_proc",
    "transition_relaunch_holds_to_launching",
]
