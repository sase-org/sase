"""Waiter scan for the ``epic_rearm`` scheduler job.

One pass lists every pending waiter (``waiting.json`` present, ``ready.json``
absent, not cancelled by a hijack, no done marker) and reads each one's
``agent_meta.json`` once. Only phase and land agents of an epic clan count.
Each waiter is classified by runner liveness and by the boot recorded in its
``process_identity``:

- a live waiter is remembered as observed after the cutoff;
- a dead waiter from a previous boot joins its epic's re-arm group;
- a dead waiter from the current boot is counted, and joins its epic's group
  as a crash only when it is past the cutoff, was not stopped, and was not
  killed by the user. Same-boot deaths are never relaunched; the job posts
  one crash notice for each instead.

The sase-core reducer decides what happens to each group's epic.
"""

from __future__ import annotations

import json
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sase.axe.wait_marker_scan import scan_waiting_markers, waiting_runner_liveness
from sase.bead.epic_rearm import (
    SLOT_ROLE_LAND,
    SLOT_ROLE_OTHER,
    epic_slot_identity,
    slot_started_at,
)
from sase.core import process_identity


@dataclass
class EpicGroup:
    """One epic's dead waiters.

    ``dirs`` holds every resolved dir: previous-boot deaths and same-boot
    crashes alike, so a settlement covers both. ``names`` holds only the
    previous-boot deaths' agent names. ``crashed`` maps each same-boot crash
    dir to its ``cl_name``.
    """

    project: str
    epic_id: str
    dirs: set[str] = field(default_factory=set)
    names: set[str] = field(default_factory=set)
    cl_name: str = ""
    land_cl_name: str = ""
    crashed: dict[str, str] = field(default_factory=dict)

    @property
    def jump_cl_name(self) -> str:
        """Return the ``cl_name`` of the land waiter, else of any member."""
        return self.land_cl_name or self.cl_name


@dataclass
class WaiterScan:
    """Everything one pass learned from the pending waiters."""

    projects: int = 0
    waiters: int = 0
    dead_previous_boot: int = 0
    dead_same_boot: int = 0
    pending_dirs: set[str] = field(default_factory=set)
    live_dirs: set[str] = field(default_factory=set)
    groups: dict[tuple[str, str], EpicGroup] = field(default_factory=dict)


def artifact_dir_key(path: Path | str) -> str:
    """Return the normalized artifact-dir key the fact collector also uses."""
    return str(Path(path).expanduser().resolve(strict=False))


def _read_meta(artifact_dir: Path) -> dict[str, Any] | None:
    try:
        with open(artifact_dir / "agent_meta.json", encoding="utf-8") as stream:
            meta = json.load(stream)
    except (OSError, json.JSONDecodeError):
        return None
    return meta if isinstance(meta, dict) else None


def _text(meta: Mapping[str, Any], key: str) -> str:
    value = meta.get(key)
    return value.strip() if isinstance(value, str) else ""


def still_pending(artifact_dir: Path) -> bool:
    """Return whether *artifact_dir* still holds an unreleased wait."""
    return (
        (artifact_dir / "waiting.json").exists()
        and not (artifact_dir / "ready.json").exists()
        and not (artifact_dir / "done.json").exists()
    )


def _crash_candidate(
    artifact_dir: Path,
    meta: Mapping[str, Any],
    key: str,
    *,
    cutoff: float | None,
    observed: Collection[str],
) -> bool:
    """Return whether a same-boot death is a crash worth one notice.

    The reducer applies the same rules; checking them here keeps epics with
    only stopped, killed, or pre-cutoff deaths out of fact collection.
    """
    if cutoff is None or meta.get("stopped_at"):
        return False
    from sase.agent._user_kill_intent import has_user_kill_intent

    if has_user_kill_intent(artifact_dir):
        return False
    if key in observed:
        return True
    started = slot_started_at(meta)
    return started is not None and started > cutoff


def _group(result: WaiterScan, project: str, epic_id: str) -> EpicGroup:
    return result.groups.setdefault(
        (project, epic_id), EpicGroup(project=project, epic_id=epic_id)
    )


def scan_epic_waiters(
    projects_dir: Path,
    *,
    boot_id: str,
    cutoff: float | None = None,
    observed: Collection[str] = (),
) -> WaiterScan:
    """Classify every pending epic waiter under *projects_dir*.

    *cutoff* and *observed* are the job's armed cutoff and the dirs a
    post-cutoff pass saw alive. They decide which same-boot deaths join a
    group as crashes; an unarmed cutoff groups none.
    """
    markers = scan_waiting_markers(projects_dir, prefer_index=True)
    result = WaiterScan(projects=markers.projects)
    for marker in markers.pending:
        artifact_dir = marker.waiting_path.parent
        if (artifact_dir / "done.json").exists():
            continue
        meta = _read_meta(artifact_dir)
        identity = epic_slot_identity(meta)
        if meta is None or identity is None or identity[1] == SLOT_ROLE_OTHER:
            continue
        epic_id, role = identity
        key = artifact_dir_key(artifact_dir)
        result.waiters += 1
        result.pending_dirs.add(key)
        liveness = waiting_runner_liveness(artifact_dir, meta)
        if liveness == "alive":
            result.live_dirs.add(key)
            continue
        if liveness != "dead":
            continue
        recorded_boot = process_identity.identity_boot_id(meta.get("process_identity"))
        if recorded_boot is None:
            continue
        cl_name = _text(meta, "cl_name")
        if recorded_boot == boot_id:
            result.dead_same_boot += 1
            if _crash_candidate(
                artifact_dir, meta, key, cutoff=cutoff, observed=observed
            ):
                group = _group(result, marker.project_name, epic_id)
                group.dirs.add(key)
                group.crashed[key] = cl_name
            continue
        result.dead_previous_boot += 1
        group = _group(result, marker.project_name, epic_id)
        group.dirs.add(key)
        name = _text(meta, "name")
        if name:
            group.names.add(name)
        if cl_name and not group.cl_name:
            group.cl_name = cl_name
        if cl_name and role == SLOT_ROLE_LAND:
            group.land_cl_name = cl_name
    return result


__all__ = [
    "EpicGroup",
    "WaiterScan",
    "artifact_dir_key",
    "scan_epic_waiters",
    "still_pending",
]
