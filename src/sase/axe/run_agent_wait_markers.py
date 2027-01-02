"""Marker and metadata persistence shared by the run agent wait barriers.

``waiting.json`` is the Tier 1-projected marker that advertises a parked agent
to the TUI and to the runner-slot queue; ``agent_meta.json`` records the durable
``wait_completed_at`` stamp that makes crossing a barrier idempotent.
"""

import json
import os
import tempfile
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sase.axe.agent_meta import AUTO_STATE_KEYS, overlay_live_auto_keys
from sase.axe.run_agent_markers import write_agent_meta
from sase.axe.run_agent_wait_ready import (
    BEAD_CANCEL_WITHDRAWAL_FIELD,
    wait_is_withdrawn,
)
from sase.core.agent_artifact_index_lifecycle import (
    update_agent_artifact_index_for_marker_mutation,
)
from sase.core.atomic_json import write_json_marker_atomic
from sase.core.runner_slots.urgency import (
    URGENCY_CAPACITY_KEY,
    URGENCY_LEVEL_KEY,
    URGENCY_PRIORITY_KEY,
)


def read_json_dict(path: Path) -> dict[str, Any] | None:
    """Load a JSON object from *path*, or None when absent or malformed."""
    try:
        with path.open(encoding="utf-8") as handle:
            value = json.load(handle)
    except (json.JSONDecodeError, OSError):
        return None
    return value if isinstance(value, dict) else None


#: Set by each poll of a queued turn whose typed limit an edit removed.
QUEUE_CAPACITY_CLEARED_KEY = "queue_capacity_cleared"


def queue_capacity_marker_fields(
    queue_capacity: int | None,
    *,
    explicit: bool,
    queue_capacity_multiplier: float | None = None,
) -> dict[str, Any]:
    """Return canonical ``waiting.json`` capacity fields.

    Readers still accept legacy ``wait_runners`` spellings. Writers emit only
    ``queue_capacity`` now that the scanner projects the canonical keys.
    """
    if queue_capacity is None and queue_capacity_multiplier is not None:
        return {"queue_capacity_multiplier": queue_capacity_multiplier}
    fields: dict[str, Any] = {"queue_capacity_explicit": explicit}
    if queue_capacity is not None:
        fields["queue_capacity"] = queue_capacity
    return fields


def slot_marker_with_capacity(
    previous: dict[str, Any] | None,
    capacity: int | None,
    explicit: bool,
    multiplier: float | None,
    from_role: bool,
    cleared: bool = False,
    urgency: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Replace the old budget as a unit, including when a multiplier disappears.

    *urgency* names the turn's level and the values that came from it.
    """
    marker = dict(previous or {})
    for key in (
        "queue_capacity",
        "queue_capacity_multiplier",
        "queue_capacity_explicit",
        "wait_runners",
        "wait_runners_explicit",
        "queue_capacity_from_role",
        QUEUE_CAPACITY_CLEARED_KEY,
        URGENCY_LEVEL_KEY,
        URGENCY_CAPACITY_KEY,
        URGENCY_PRIORITY_KEY,
    ):
        marker.pop(key, None)
    marker.update(
        queue_capacity_marker_fields(
            capacity if capacity is not None or multiplier is not None else 0,
            explicit=explicit,
            queue_capacity_multiplier=multiplier,
        )
    )
    if from_role:
        marker["queue_capacity_from_role"] = True
    if cleared:
        marker[QUEUE_CAPACITY_CLEARED_KEY] = True
    marker.update(urgency or {})
    return marker


def hold_marker_fields(blockers: object) -> dict[str, Any]:
    """Return ``waiting.json`` hold fields for the active hold-barrier blocker.

    ``held_by``/``hold_expires_at`` are written by the candidate's own runner
    (same writer, same file) from the decision blockers Rust already
    evaluated, so a fresh poll self-heals a stale value once the hold
    releases: an empty dict clears both fields.
    """
    if isinstance(blockers, list):
        for blocker in blockers:
            if not isinstance(blocker, dict) or blocker.get("code") != "hold-barrier":
                continue
            fields: dict[str, Any] = {}
            held_by = blocker.get("held_by")
            if isinstance(held_by, str) and held_by:
                fields["held_by"] = held_by
            hold_expires_at = blocker.get("hold_expires_at")
            if isinstance(hold_expires_at, (int, float)) and not isinstance(
                hold_expires_at, bool
            ):
                fields["hold_expires_at"] = hold_expires_at
            return fields
    return {}


#: ``waiting.json`` fields that park an agent on a dependency. A marker carrying
#: any non-empty one of these must nudge the project refresh pulse so the
#: ``wait_checks`` fs trigger fires; pure runner-slot queue markers carry none
#: of them and must not cause wake churn. ``wait_for_epics_of`` is a subset of
#: ``waiting_for`` by construction but is listed so a lone epics marker still
#: counts as a dependency wait.
_DEPENDENCY_WAIT_FIELDS = (
    "waiting_for",
    "wait_for_artifacts",
    "wait_for_fork_sources",
    "wait_for_epics_of",
    "wait_for_beads",
    "wait_for_hoods",
)


#: ``waiting.json`` field that says when and how the dependencies were released.
#: Only a wait with a time floor carries it, because only that one goes on
#: afterwards. See ``run_agent_wait_progress``.
DEPENDENCY_RELEASE_FIELD = "dependency_release"


def waiting_payload_has_dependencies(payload: Mapping[str, Any]) -> bool:
    """Return True when a ``waiting.json`` payload parks on dependencies."""
    for key in _DEPENDENCY_WAIT_FIELDS:
        value = payload.get(key)
        if isinstance(value, (list, tuple, set, frozenset)):
            if len(value):
                return True
        elif value:
            return True
    return False


def touch_project_refresh_pulse_for_artifacts_dir(artifacts_dir: str) -> None:
    """Nudge the project refresh pulse best-effort; never raises."""
    try:
        from sase.turns.settlement import (
            project_name_from_artifacts_dir,
            touch_turn_refresh_pulse,
        )

        touch_turn_refresh_pulse(project_name_from_artifacts_dir(artifacts_dir))
    except Exception:  # noqa: BLE001 - pulse must never fail the marker write
        pass


def write_waiting_marker(
    artifacts_dir: str,
    waiting_data: dict[str, Any],
) -> None:
    """Publish ``waiting.json`` and refresh the Tier 1 artifact index.

    The marker is all that a later boot knows about the wait and the place in
    the queue, so it must survive a loss of power, and never half-written.
    """
    payload = dict(waiting_data)
    payload.pop("wait_runners", None)
    payload.pop("wait_runners_explicit", None)
    write_json_marker_atomic(
        Path(artifacts_dir) / "waiting.json",
        payload,
        mkdir_parents=False,
        sync_parent=True,
    )
    update_agent_artifact_index_for_marker_mutation(artifacts_dir)
    if waiting_payload_has_dependencies(payload):
        touch_project_refresh_pulse_for_artifacts_dir(artifacts_dir)


def update_waiting_marker(
    artifacts_dir: str,
    change: Callable[[dict[str, Any]], None],
) -> dict[str, Any] | None:
    """Change ``waiting.json`` in place and return it, or None if there is none.

    *change* gets the marker as it is now, under the locks that every other
    writer of a parked wait takes, so their edits are kept.
    """
    from sase.core.agent_directive_lock import (
        agent_directive_lock,
        runner_slot_marker_lock,
    )

    waiting_path = Path(artifacts_dir) / "waiting.json"
    if not waiting_path.exists():
        return None
    with agent_directive_lock(Path(artifacts_dir)), runner_slot_marker_lock():
        waiting = read_json_dict(waiting_path)
        if waiting is None:
            return None
        before = dict(waiting)
        change(waiting)
        if waiting == before:
            return waiting
        write_json_marker_atomic(
            waiting_path, waiting, mkdir_parents=False, sync_parent=True
        )
    update_agent_artifact_index_for_marker_mutation(artifacts_dir)
    return waiting


def publish_ready_marker(
    artifacts_dir: str,
    payload: dict[str, Any],
) -> bool:
    """Atomically publish ``ready.json``; the first writer wins.

    The payload is written to a hidden temp file in the same directory
    (flushed + fsynced) and then published with a no-clobber
    :func:`os.link`, so a runner can never observe a half-written marker
    and a late tick can never overwrite an existing one.

    Returns ``False`` without writing anything when ``waiting.json`` is
    already gone, was withdrawn, or another writer published first.
    Returns ``True`` only when this call
    published. Other :class:`OSError` failures propagate to the caller.
    """
    ready_path = os.path.join(artifacts_dir, "ready.json")
    waiting_path = Path(artifacts_dir) / "waiting.json"
    waiting = read_json_dict(waiting_path)
    if not waiting_path.exists() or wait_is_withdrawn(waiting):
        return False
    fd, temp_name = tempfile.mkstemp(
        prefix=".ready.json.",
        suffix=".tmp",
        dir=artifacts_dir,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2)
            f.flush()
            os.fsync(f.fileno())
        try:
            waiting = read_json_dict(waiting_path)
            if not waiting_path.exists() or wait_is_withdrawn(waiting):
                return False
            os.link(temp_name, ready_path)
        except FileExistsError:
            return False
        except OSError:
            if os.path.exists(ready_path):
                return False
            os.replace(temp_name, ready_path)
        return True
    finally:
        try:
            os.unlink(temp_name)
        except OSError:
            pass


def cancel_waiting_marker_for_hijack(
    artifacts_dir: str,
    hijack_id: str,
) -> bool:
    """Durably prevent this turn's wait barrier from releasing after hijack.

    The marker remains as a tombstone so a late ``wait_checks`` publication
    and the runner's direct dependency fallback can both observe the cancel.
    Waiters whose markers refer to this turn are separate files and are left
    untouched.
    """
    from sase.core.agent_directive_lock import (
        agent_directive_lock,
        runner_slot_marker_lock,
    )

    with agent_directive_lock(Path(artifacts_dir)):
        with runner_slot_marker_lock():
            cancelled = _cancel_waiting_marker_for_hijack(artifacts_dir, hijack_id)
    if cancelled:
        try:
            update_agent_artifact_index_for_marker_mutation(artifacts_dir)
        except Exception:  # noqa: BLE001 - the durable tombstone is authoritative.
            pass
    return cancelled


def _cancel_waiting_marker_for_hijack(artifacts_dir: str, hijack_id: str) -> bool:
    """Write the cancellation while directive and admission writers are locked."""
    waiting_path = Path(artifacts_dir) / "waiting.json"
    waiting = read_json_dict(waiting_path)
    if waiting is None:
        if not waiting_path.exists():
            return True
        waiting = {}
    if waiting.get("cancelled_by_hijack") is True:
        return waiting.get("hijack_id") == hijack_id

    waiting.update(
        {
            "cancelled_by_hijack": True,
            "hijack_id": hijack_id,
            "cancelled_at": datetime.now(UTC).isoformat(),
        }
    )
    _replace_waiting_marker(artifacts_dir, waiting)
    return True


def withdraw_wait_for_bead_cancel(
    artifacts_dir: str, *, canceled_bead_id: str, close_event_id: str
) -> None:
    """Keep this turn's wait from ever releasing it, because its bead was canceled.

    Like :func:`cancel_waiting_marker_for_hijack`, this leaves the marker in
    place for a release that is already on its way, and touches no other turn's
    wait. A turn that does not wait is left as it is. Remove the marker with
    :func:`remove_finished_wait` once the turn is over.
    """
    from sase.core.agent_directive_lock import (
        agent_directive_lock,
        runner_slot_marker_lock,
    )

    waiting_path = Path(artifacts_dir) / "waiting.json"
    if not waiting_path.exists():
        return
    with agent_directive_lock(Path(artifacts_dir)), runner_slot_marker_lock():
        if not waiting_path.exists():
            return
        waiting = read_json_dict(waiting_path) or {}
        if BEAD_CANCEL_WITHDRAWAL_FIELD not in waiting:
            waiting[BEAD_CANCEL_WITHDRAWAL_FIELD] = {
                "canceled_bead_id": canceled_bead_id,
                "close_event_id": close_event_id,
                "withdrawn_at": datetime.now(UTC).isoformat(),
            }
            _replace_waiting_marker(artifacts_dir, waiting)
    update_agent_artifact_index_for_marker_mutation(artifacts_dir)


def remove_finished_wait(artifacts_dir: str) -> None:
    """Remove the wait of a turn that is over, and its release.

    Raises ``OSError`` when a marker stays behind.
    """
    from sase.core.agent_directive_lock import (
        agent_directive_lock,
        runner_slot_marker_lock,
    )

    directory = Path(artifacts_dir)
    ready_path, waiting_path = directory / "ready.json", directory / "waiting.json"
    if not ready_path.exists() and not waiting_path.exists():
        return
    with agent_directive_lock(directory), runner_slot_marker_lock():
        ready_path.unlink(missing_ok=True)
        waiting_path.unlink(missing_ok=True)
    update_agent_artifact_index_for_marker_mutation(artifacts_dir)


def _replace_waiting_marker(artifacts_dir: str, waiting: dict[str, Any]) -> None:
    """Replace ``waiting.json`` in one step and drop a release that came before."""
    waiting_path = Path(artifacts_dir) / "waiting.json"
    fd, temp_name = tempfile.mkstemp(
        prefix=".waiting.json.withdrawn.",
        suffix=".tmp",
        dir=artifacts_dir,
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(waiting, stream, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, waiting_path)
    finally:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
    try:
        os.unlink(Path(artifacts_dir) / "ready.json")
    except OSError:
        pass


def remove_waiting_marker(artifacts_dir: str) -> None:
    """Delete ``waiting.json`` and refresh the Tier 1 artifact index."""
    try:
        os.unlink(os.path.join(artifacts_dir, "waiting.json"))
    except FileNotFoundError:
        return
    update_agent_artifact_index_for_marker_mutation(artifacts_dir)


#: ``wait_release_source`` values stamped into ``agent_meta.json``.
#:
#: - ``startup``: resolved before parking (up-front fast path).
#: - ``ready_json``: released by a ``wait_checks`` ``ready.json`` marker.
#: - ``manual``: released by a marker carrying ``unwait: true`` (TUI run-now).
#: - ``runner_fallback``: released by the runner's periodic direct resolution.
#: - ``timer``: duration-only or until-only waits with no dependencies.
WAIT_RELEASE_SOURCES = (
    "startup",
    "ready_json",
    "manual",
    "runner_fallback",
    "timer",
)

#: Sources whose release latency is measured against the dependency-satisfied
#: instant. ``startup`` resolves synchronously before parking, ``manual`` is
#: an operator action rather than a dependency release, and ``timer`` has no
#: dependencies, so none of them stamp satisfied-at/latency keys.
_LATENCY_MEASURED_SOURCES = ("ready_json", "runner_fallback")


def record_wait_completed_at(
    artifacts_dir: str,
    agent_meta: dict[str, Any],
    *,
    wait_release_source: str | None = None,
    wait_dependencies_satisfied_at: float | None = None,
    wait_released_at: float | None = None,
) -> str:
    """Persist the wait-barrier completion timestamp plus release telemetry.

    The telemetry keys (``wait_release_source``,
    ``wait_dependencies_satisfied_at``, ``wait_release_latency_s``) are
    stamped only in the branch that first stamps ``wait_completed_at``; the
    existing disk-stamp short-circuit (refreshed runner) writes nothing new,
    keeping the stamp idempotent. Satisfied-at/latency keys are recorded
    only for ``ready_json`` / ``runner_fallback`` releases with a known
    satisfied instant.
    """
    meta_path = os.path.join(artifacts_dir, "agent_meta.json")
    disk_meta: dict[str, Any] | None = None
    try:
        with open(meta_path, encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            disk_meta = loaded
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        pass

    disk_wait_completed_at = (disk_meta or {}).get("wait_completed_at")
    if isinstance(disk_wait_completed_at, str) and disk_wait_completed_at:
        agent_meta["wait_completed_at"] = disk_wait_completed_at
        return disk_wait_completed_at

    memory_wait_completed_at = agent_meta.get("wait_completed_at")
    wait_completed_at = (
        memory_wait_completed_at
        if isinstance(memory_wait_completed_at, str) and memory_wait_completed_at
        else datetime.now(UTC).isoformat()
    )
    merged_meta = {
        **(disk_meta or {}),
        **agent_meta,
        "wait_completed_at": wait_completed_at,
    }
    if wait_release_source in WAIT_RELEASE_SOURCES:
        merged_meta["wait_release_source"] = wait_release_source
        satisfied = (
            float(wait_dependencies_satisfied_at)
            if isinstance(wait_dependencies_satisfied_at, (int, float))
            and not isinstance(wait_dependencies_satisfied_at, bool)
            else None
        )
        if wait_release_source in _LATENCY_MEASURED_SOURCES and satisfied is not None:
            merged_meta["wait_dependencies_satisfied_at"] = satisfied
            if isinstance(wait_released_at, (int, float)) and not isinstance(
                wait_released_at, bool
            ):
                merged_meta["wait_release_latency_s"] = max(
                    0.0, float(wait_released_at) - satisfied
                )
    # Memory-wins merge must not resurrect auto state an ``A`` toggle
    # stripped from disk: the live on-disk auto keys win. A failed read
    # passes None so the overlay passes through instead of stripping.
    overlay_live_auto_keys(artifacts_dir, merged_meta, disk_meta=disk_meta)
    for key in AUTO_STATE_KEYS:
        if key not in merged_meta:
            agent_meta.pop(key, None)
    agent_meta.update(merged_meta)
    write_agent_meta(artifacts_dir, merged_meta)
    return wait_completed_at
