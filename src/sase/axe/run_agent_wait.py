"""Dependency and time-based waiting helpers for the run agent runner.

The implementation is split by responsibility:
- ``run_agent_wait_markers`` persists ``waiting.json`` and the durable
  ``wait_completed_at`` stamp.
- ``run_agent_wait_progress`` reads back how far a wait has come, and keeps its
  clock running while no process waits.
- ``run_agent_wait_deps`` resolves agent, artifact, and bead dependencies.
- ``run_agent_wait_slots`` enforces the global participating-agent cap.

This module owns the barrier itself: the wait that a runner blocks on before it
starts its workflow.
"""

import os
import signal
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.axe.run_agent_wait_deps import (
    mark_bead_wait_sync_hint,
    read_ready_result,
    resolve_initial_wait_release,
    waiting_marker_dependencies_resolved,
)
from sase.axe.run_agent_wait_markers import (
    read_json_dict,
    record_wait_completed_at,
    write_waiting_marker,
)
from sase.axe.run_agent_wait_progress import (
    DependencyRelease,
    epoch_time,
    iso_time,
    lean_wait_release,
    load_saved_wait,
    ready_marker_time,
    save_dependency_release,
    start_saved_clock,
)
from sase.axe.run_agent_wait_ready import wait_is_withdrawn
from sase.axe.runner_idle_memory import (
    IDLE_TRIM_INTERVAL_SECONDS,
    release_idle_memory,
)
from sase.axe.runner_lifecycle_phase import mark_lifecycle_phase
from sase.axe.runner_signals import was_killed
from sase.agent.cut_off import stop_was_requested
from sase.core.agent_artifact_index_lifecycle import (
    update_agent_artifact_index_for_marker_mutation,
)
from sase.core.wait_dependency_resolution import WaitReleaseDecision

_WAIT_DEPENDENCY_FALLBACK_INTERVAL = 60.0
_WAIT_BEAD_HINT_FALLBACK_INTERVAL = 600.0
_WAIT_READY_POLL_INTERVAL = 0.5
_WAIT_TIME_POLL_INTERVAL = 2.0
LEAN_WAIT_HANDOFF_AFTER_SECONDS = 30.0

#: Hands the wait to the lean waiter: ``(mode, deadline, blocked since)``.
LeanWaitHandoff = Callable[[str, float | None, float], bool]


@dataclass(frozen=True)
class _Conditions:
    """What a prompt asks to wait for."""

    names: list[str]
    identity_deps: list[dict[str, Any]]
    fork_sources: list[dict[str, Any]]
    beads: list[str]
    hoods: list[str]
    epics_of: list[str]
    duration: float | None
    wait_until: str | None

    @property
    def has_dependencies(self) -> bool:
        return bool(
            self.names
            or self.identity_deps
            or self.fork_sources
            or self.beads
            or self.hoods
        )

    def describe(self) -> str:
        parts = []
        if self.names:
            parts.append(f"agents: {', '.join(self.names)}")
        if self.identity_deps:
            parts.append(
                "artifacts: "
                + ", ".join(_identity_dep_label(dep) for dep in self.identity_deps)
            )
        if self.beads:
            parts.append(f"beads: {', '.join(self.beads)}")
        if self.hoods:
            parts.append(f"hoods: {', '.join(self.hoods)}")
        if self.duration is not None:
            parts.append(f"duration: {self.duration:.0f}s")
        if self.wait_until is not None:
            parts.append(f"until: {self.wait_until}")
        return " and ".join(parts)

    def marker_fields(self, decision: WaitReleaseDecision | None) -> dict[str, Any]:
        """Return the ``waiting.json`` fields of a wait that begins now."""
        fields: dict[str, Any] = {}
        if self.identity_deps:
            fields["wait_for_artifacts"] = self.identity_deps
        if self.fork_sources:
            fields["wait_for_fork_sources"] = self.fork_sources
        if self.beads:
            fields["wait_for_beads"] = self.beads
        if self.hoods:
            fields["wait_for_hoods"] = self.hoods
        if self.epics_of:
            assert set(self.epics_of) <= set(self.names)
            fields["wait_for_epics_of"] = list(self.epics_of)
        if self.duration is not None:
            fields["wait_duration"] = self.duration
        if self.wait_until is not None:
            fields["wait_until"] = self.wait_until
        if decision is not None and decision.patch is not None:
            fields["wait_for_beads"] = list(decision.patch.wait_for_beads)
            fields["resolved_deps"] = list(decision.patch.resolved_deps)
            fields["wait_epic_follows"] = [
                dict(entry) for entry in decision.patch.wait_epic_follows
            ]
        return fields


@dataclass(frozen=True)
class _ParkResult:
    """How one parked stretch of a wait ended."""

    blocked: bool = False
    handed_off: bool = False
    release: DependencyRelease | None = None


def remaining_until(wait_until: str) -> float:
    """Seconds remaining until the ISO 8601 target time."""
    return max(0.0, epoch_time(wait_until) - time.time())


def _identity_dep_label(dep: dict[str, Any]) -> str:
    if dep.get("target") == "turn":
        turn_name = dep.get("turn_name")
        if isinstance(turn_name, str) and turn_name:
            return turn_name
    name = dep.get("name")
    if isinstance(name, str) and name:
        return name
    project_name = dep.get("project_name")
    timestamp = dep.get("timestamp")
    if isinstance(project_name, str) and project_name and isinstance(timestamp, str):
        return f"{project_name}:{timestamp}"
    artifact_dir = dep.get("artifact_dir")
    if isinstance(artifact_dir, str) and artifact_dir:
        return artifact_dir
    return "artifact dependency"


def _remove_wait_markers(artifacts_dir: str) -> None:
    """Remove both rendezvous markers and refresh the index after mutation.

    A run that was cut off keeps them. They are the only record of its wait.
    """
    if was_killed() and not stop_was_requested(artifacts_dir):
        return
    changed = False
    for filename in ("waiting.json", "ready.json"):
        try:
            os.unlink(os.path.join(artifacts_dir, filename))
            changed = True
        except OSError:
            pass
    if changed:
        update_agent_artifact_index_for_marker_mutation(artifacts_dir)


def _discard_finished_wait_markers(artifacts_dir: str) -> None:
    """Remove what a runner left behind that ended just after its wait did.

    The agent's place in the queue stays, and so does a withdrawn wait.
    """
    marker = read_json_dict(Path(artifacts_dir) / "waiting.json")
    if wait_is_withdrawn(marker):
        return
    if marker is None or "slot_requested_at" not in marker:
        _remove_wait_markers(artifacts_dir)
        return
    try:
        os.unlink(os.path.join(artifacts_dir, "ready.json"))
    except OSError:
        pass


def _wait_already_completed(artifacts_dir: str, agent_meta: dict[str, Any]) -> bool:
    """Return whether this turn has crossed the barrier before, in any process."""
    completed_at = agent_meta.get("wait_completed_at")
    if isinstance(completed_at, str) and completed_at:
        return True
    disk_meta = read_json_dict(Path(artifacts_dir) / "agent_meta.json") or {}
    completed_at = disk_meta.get("wait_completed_at")
    if isinstance(completed_at, str) and completed_at:
        agent_meta["wait_completed_at"] = completed_at
        return True
    return False


def _finish_wait(
    artifacts_dir: str,
    agent_meta: dict[str, Any],
    release: DependencyRelease | None,
    *,
    has_beads: bool,
) -> None:
    """Record that the wait is over and remove its markers.

    A wait without a *release* had no dependencies and ran out by itself. One
    that was withdrawn never ends: the runner stays parked for the stop that is
    on its way.
    """
    waiting_path = Path(artifacts_dir) / "waiting.json"
    while not was_killed() and wait_is_withdrawn(read_json_dict(waiting_path)):
        time.sleep(_WAIT_TIME_POLL_INTERVAL)
    if not was_killed():
        if release is None:
            record_wait_completed_at(
                artifacts_dir, agent_meta, wait_release_source="timer"
            )
        else:
            record_wait_completed_at(
                artifacts_dir,
                agent_meta,
                wait_release_source=release.source,
                # Bead-close times are not observable; stamp no satisfied-at.
                wait_dependencies_satisfied_at=(
                    None if has_beads else release.satisfied_at
                ),
                wait_released_at=release.released_at,
            )
    _remove_wait_markers(artifacts_dir)


def _wait_for_floor(floor: str | None) -> bool:
    """Sleep out the time floor behind the dependencies; return if it blocked."""
    if floor is None or was_killed():
        return False
    blocked = False
    remaining = remaining_until(floor)
    if remaining > 0:
        print(f"Dependencies satisfied, waiting until {floor}")
        while remaining > 0 and not was_killed():
            blocked = True
            time.sleep(min(_WAIT_TIME_POLL_INTERVAL, remaining))
            remaining = remaining_until(floor)
    return blocked


def _resume_lean_wait_result(
    result: Mapping[str, Any],
    *,
    artifacts_dir: str,
    agent_meta: dict[str, Any],
    has_dependencies: bool,
    has_beads: bool,
    duration: float | None,
    wait_until: str | None,
) -> bool:
    """Finish a lean wait after the refreshed runner returns from exec."""
    if result.get("outcome") != "released":
        raise ValueError("only a released lean-wait result can resume the barrier")
    source = result.get("release_source")
    if source not in {"ready_json", "manual", "runner_fallback", "timer"}:
        raise ValueError("released lean-wait result has an invalid release_source")

    release: DependencyRelease | None = None
    if has_dependencies:
        release = lean_wait_release(result) or DependencyRelease(time.time(), source)
        if not was_killed():
            release, floor = save_dependency_release(
                artifacts_dir, release, duration=duration, wait_until=wait_until
            )
            _wait_for_floor(floor)

    _finish_wait(artifacts_dir, agent_meta, release, has_beads=has_beads)
    if was_killed():
        raise SystemExit(128 + signal.SIGTERM)
    print(f"Lean waiter returned to runner (outcome=released, source={source})")
    return True


def _park_on_dependencies(
    artifacts_dir: str,
    *,
    project_name: str | None,
    has_beads: bool,
    taken_up: bool,
    lean_wait_handoff: LeanWaitHandoff | None,
) -> _ParkResult:
    """Poll until the dependencies in ``waiting.json`` release the runner.

    Polls primarily for ready.json (written by the wait_checks lumberjack chop),
    with a coarse direct-resolution fallback so chop outages cannot strand the
    runner forever. A wait that is *taken_up* again resolves directly at once.
    """
    waiting_path = Path(artifacts_dir) / "waiting.json"
    ready_path = os.path.join(artifacts_dir, "ready.json")
    blocked = False
    next_fallback_at = (
        time.monotonic() + (0.0 if taken_up else _WAIT_DEPENDENCY_FALLBACK_INTERVAL)
        if project_name
        else None
    )
    next_bead_hint_at = (
        time.monotonic() + _WAIT_BEAD_HINT_FALLBACK_INTERVAL
        if project_name and has_beads
        else None
    )
    next_trim_at = time.monotonic() + IDLE_TRIM_INTERVAL_SECONDS
    blocked_since = time.time()
    next_handoff_at = time.monotonic() + LEAN_WAIT_HANDOFF_AFTER_SECONDS
    while True:
        if os.path.exists(ready_path):
            ready_result = read_ready_result(ready_path)
            if ready_result:
                # The marker can be older than this process, and the clock of a
                # time floor has run since then.
                published_at = ready_marker_time(ready_path) if taken_up else None
                now = time.time()
                released_at = min(published_at, now) if published_at else now
                # ``read_ready_result`` may be a stubbed plain bool in
                # tests; telemetry fields default to absent there.
                if getattr(ready_result, "unwait", False):
                    release = DependencyRelease(released_at, "manual")
                else:
                    release = DependencyRelease(
                        released_at,
                        "ready_json",
                        getattr(ready_result, "dependencies_satisfied_at", None),
                    )
                return _ParkResult(blocked=blocked, release=release)
        if was_killed():
            return _ParkResult(blocked=blocked)
        tick = time.monotonic()
        if lean_wait_handoff is not None and tick >= next_handoff_at:
            if lean_wait_handoff("dependency", None, blocked_since):
                return _ParkResult(blocked=True, handed_off=True)
            next_handoff_at = tick + LEAN_WAIT_HANDOFF_AFTER_SECONDS
        if next_fallback_at is not None and tick >= next_fallback_at:
            if next_bead_hint_at is not None and tick >= next_bead_hint_at:
                mark_bead_wait_sync_hint(project_name)
                next_bead_hint_at = tick + _WAIT_BEAD_HINT_FALLBACK_INTERVAL
            fallback_result = waiting_marker_dependencies_resolved(
                waiting_path,
                project_name=project_name,
                artifacts_dir=artifacts_dir,
            )
            if fallback_result:
                print(
                    "Dependencies satisfied by runner fallback "
                    "(ready.json not observed)"
                )
                return _ParkResult(
                    blocked=blocked,
                    release=DependencyRelease(
                        time.time(),
                        "runner_fallback",
                        getattr(fallback_result, "satisfied_at", None),
                    ),
                )
            next_fallback_at = tick + _WAIT_DEPENDENCY_FALLBACK_INTERVAL
        blocked = True
        # Fallback resolution allocates; release what it leaves behind
        # instead of growing the parked runner again.
        if tick >= next_trim_at:
            release_idle_memory()
            next_trim_at = tick + IDLE_TRIM_INTERVAL_SECONDS
        time.sleep(_WAIT_READY_POLL_INTERVAL)


def _park_until(
    deadline: str,
    *,
    mode: str,
    lean_wait_handoff: LeanWaitHandoff | None,
) -> _ParkResult:
    """Sleep until *deadline*, in *mode* ``"duration"`` or ``"until"``."""
    blocked = False
    remaining = remaining_until(deadline)
    blocked_since = time.time()
    next_handoff_at = time.monotonic() + LEAN_WAIT_HANDOFF_AFTER_SECONDS
    while remaining > 0 and not was_killed():
        tick = time.monotonic()
        if (
            lean_wait_handoff is not None
            and (mode == "until" or remaining >= LEAN_WAIT_HANDOFF_AFTER_SECONDS)
            and tick >= next_handoff_at
        ):
            if lean_wait_handoff(mode, epoch_time(deadline), blocked_since):
                return _ParkResult(blocked=True, handed_off=True)
            next_handoff_at = tick + LEAN_WAIT_HANDOFF_AFTER_SECONDS
        blocked = True
        time.sleep(min(_WAIT_TIME_POLL_INTERVAL, remaining))
        remaining = remaining_until(deadline)
    return _ParkResult(blocked=blocked)


def wait_for_dependencies(
    wait_names: list[str],
    artifacts_dir: str,
    cl_name: str,
    timestamp: str,
    agent_meta: dict[str, Any],
    *,
    project_name: str | None = None,
    wait_identity_deps: list[dict[str, Any]] | None = None,
    wait_fork_sources: list[dict[str, Any]] | None = None,
    wait_beads: list[str] | None = None,
    wait_hoods: list[str] | None = None,
    duration: float | None = None,
    wait_until: str | None = None,
    wait_for_epics_of: list[str] | None = None,
    lean_wait_handoff: LeanWaitHandoff | None = None,
    lean_wait_result: Mapping[str, Any] | None = None,
) -> bool:
    """Wait for named agent dependencies, a duration, or an absolute time.

    When agent or bead dependencies are present, writes waiting.json and polls
    for ready.json, periodically resolving the dependencies directly as a
    fallback. When *duration* is set alongside dependencies, the duration starts
    after dependency resolution; without dependencies, the duration starts
    immediately. When *wait_until* is set (ISO 8601 timestamp), the agent won't
    start before that wall-clock time.

    A turn whose waiting.json is still there takes that wait up where it stopped.
    The marker then decides what is left to wait for, not the arguments.

    Returns whether the process actually blocked. Exits with SIGTERM code if
    killed during the wait.
    """
    mark_lifecycle_phase(artifacts_dir, "waiting")

    conditions = _Conditions(
        names=wait_names,
        identity_deps=list(wait_identity_deps or []),
        fork_sources=list(wait_fork_sources or []),
        beads=list(wait_beads or []),
        hoods=list(wait_hoods or []),
        epics_of=list(wait_for_epics_of or []),
        duration=duration,
        wait_until=wait_until,
    )
    has_dependencies = conditions.has_dependencies
    has_beads = bool(conditions.beads)
    saved = load_saved_wait(artifacts_dir, timestamp)
    if saved is not None:
        has_dependencies, has_beads = saved.has_dependencies, saved.has_beads
        duration, wait_until = saved.duration, saved.wait_until

    if lean_wait_result is not None:
        return _resume_lean_wait_result(
            lean_wait_result,
            artifacts_dir=artifacts_dir,
            agent_meta=agent_meta,
            has_dependencies=has_dependencies,
            has_beads=has_beads,
            duration=duration,
            wait_until=wait_until,
        )

    # A refreshed runner has already crossed the barrier. This durable fast path
    # also prevents duration and mixed dependency waits from running twice.
    if _wait_already_completed(artifacts_dir, agent_meta):
        _discard_finished_wait_markers(artifacts_dir)
        print("Dependency wait already completed, proceeding without waiting")
        return False
    if saved is not None and saved.queued:
        print("Already queued for a runner slot, proceeding without waiting")
        return False

    initial_decision: WaitReleaseDecision | None = None
    if saved is None and has_dependencies and duration is None and wait_until is None:
        initial_decision = resolve_initial_wait_release(
            wait_names,
            conditions.identity_deps,
            wait_fork_sources=conditions.fork_sources,
            wait_beads=conditions.beads,
            wait_hoods=conditions.hoods,
            wait_for_epics_of=conditions.epics_of,
            project_name=project_name,
            artifacts_dir=artifacts_dir,
        )
        if initial_decision.releasable:
            print("Dependencies already satisfied, proceeding without waiting")
            if not was_killed():
                record_wait_completed_at(
                    artifacts_dir, agent_meta, wait_release_source="startup"
                )
            return False

    # Every branch below parks this process. The bootstrap that ran before this
    # call peaked near half a gigabyte and has already dropped almost all of
    # it, so hand those pages back now rather than holding them for the whole
    # wait -- which is hours on a busy host, across dozens of parked runners.
    release_idle_memory()

    marker = {
        "waiting_for": wait_names,
        "patch_name": cl_name,
        "cl_name": cl_name,
        "timestamp": timestamp,
        **conditions.marker_fields(initial_decision),
    }
    if saved is not None:
        print("Taking up the wait that this agent had begun")
    blocked = False
    release: DependencyRelease | None = None
    if has_dependencies:
        # --- Dependency path (with optional duration/time floor) ---
        if saved is None:
            write_waiting_marker(artifacts_dir, marker)
            print(f"Waiting for {conditions.describe()}")
        elif not saved.withdrawn:
            release = saved.release
        if release is None:
            parked = _park_on_dependencies(
                artifacts_dir,
                project_name=project_name,
                has_beads=has_beads,
                taken_up=saved is not None,
                lean_wait_handoff=lean_wait_handoff,
            )
            if parked.handed_off:
                return True
            blocked, release = parked.blocked, parked.release
        if release is not None and not was_killed():
            release, floor = save_dependency_release(
                artifacts_dir, release, duration=duration, wait_until=wait_until
            )
            blocked = _wait_for_floor(floor) or blocked
    elif saved is None or not saved.withdrawn:
        # --- Time-only path (no agent-name dependencies) ---
        mode = "until" if duration is None else "duration"
        if saved is None:
            # The marker shows the TUI that the agent is WAITING, and holds the
            # deadline for the process that takes the wait up again.
            if duration is not None:
                wait_until = iso_time(time.time() + duration)
            assert wait_until is not None
            write_waiting_marker(artifacts_dir, {**marker, "wait_until": wait_until})
        elif wait_until is None:
            assert duration is not None
            wait_until = start_saved_clock(artifacts_dir, duration)
        if saved is None and duration is not None:
            print(f"Waiting for duration: {duration:.0f}s")
        else:
            print(f"Waiting until: {wait_until}")
        parked = _park_until(wait_until, mode=mode, lean_wait_handoff=lean_wait_handoff)
        if parked.handed_off:
            return True
        blocked = parked.blocked

    _finish_wait(artifacts_dir, agent_meta, release, has_beads=has_beads)

    if was_killed():
        print("Agent killed while waiting", file=sys.stderr)
        sys.exit(128 + 15)  # SIGTERM

    print("All dependencies satisfied, proceeding with workflow")
    return blocked
