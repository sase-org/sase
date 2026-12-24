"""Find the queued launches of canceled beads, and cancel them one by one.

A queued launch has no runner and no turn directory yet. It is one unit of a
launch bundle, and the bundle's admission journal says how far it got. Units of
one bundle can work for different beads, so a bundle is never canceled whole.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.agent.bead_stop.report import AgentState
from sase.agent.bead_stop.scope import BeadScope
from sase.agent.launch_admission_engine_helpers import TERMINAL_PHASES
from sase.core.agent_launch_wire import AgentUnitWire


@dataclass(frozen=True, slots=True)
class LaunchFacts:
    """One unit of a launch bundle, as its journal describes it right now."""

    key: str
    name: str
    project: str
    state: AgentState
    """``launch``, ``starting`` for a runner that has written nothing yet, or
    ``ended`` for a unit that was canceled."""

    bundle_dir: Path
    unit: str
    """Which dispatch this is; its runner records the same."""

    launch_bead: Mapping[str, str]
    standing: str
    machine: str | None = None
    """The other machine that has it, or may have it."""

    @property
    def settled(self) -> bool:
        return self.state == "ended"

    def for_core(self) -> dict[str, Any]:
        """Return the agent facts that the core cancel rule judges."""
        return {"key": self.key, "settled": self.settled, **self.launch_bead}


@dataclass(frozen=True, slots=True)
class _LaunchScan:
    launches: tuple[LaunchFacts, ...]
    gaps: tuple[str, ...]


def read_launches(scope: BeadScope) -> _LaunchScan:
    """Return the units in *scope*'s project that were launched for its beads.

    Leaves out a unit whose runner has written its metadata, because the runner
    is a turn, and a unit that ended in any other way than a cancel. Only reads.

    Call this before looking for turns. The other way round, a unit that is
    dispatched in between would show up in neither.
    """
    launches: list[LaunchFacts] = []
    gaps: list[str] = []
    for bundle in _bundles():
        try:
            launches.extend(_bundle_launches(bundle, scope))
        except Exception as exc:  # noqa: BLE001 - an unread launch proves nothing.
            gaps.append(f"launch {bundle.name} could not be read: {exc}")
    return _LaunchScan(tuple(launches), tuple(gaps))


def cancel_launch(launch: LaunchFacts, beads_dir: Path) -> bool:
    """Cancel *launch* if its bead in *beads_dir* is still canceled.

    Asks the core rule again under the bundle's lock, and starts nothing.
    Returns ``False`` while a coordinator admits the bundle. That coordinator
    cancels the unit itself, so look again later. A unit that is already being
    dispatched is not touched either way.
    """
    from sase.agent.launch_admission import cancel_units_of_canceled_beads

    return cancel_units_of_canceled_beads(
        launch.bundle_dir, bead_stores={launch.project: beads_dir}
    )


def _bundles() -> Iterator[Path]:
    """Yield every launch bundle that was admitted, direct and approved ones."""
    from sase.agent.direct_typed_launch import typed_launches_dir
    from sase.agent.launch_admission_store import admission_dir
    from sase.notification_gates.paths import interaction_requests_dir

    for root in (typed_launches_dir(), interaction_requests_dir() / "launch"):
        if root.is_dir():
            yield from (path for path in root.iterdir() if admission_dir(path).is_dir())


def _bundle_launches(bundle: Path, scope: BeadScope) -> Iterator[LaunchFacts]:
    """Yield the units of *bundle* that count, or nothing for most bundles.

    A bundle whose first pass has yet to record its beads gives nothing either.
    What it records then is newer than this look, so it knows of the cancel.
    """
    from sase.agent.launch_admission_beads import read_unit_launch_beads
    from sase.agent.launch_admission_request_data import typed_plan_from_request
    from sase.agent.launch_admission_runtime import resolve_unit_project
    from sase.agent.launch_admission_store import admission_dir, read_unit_states
    from sase.agent.launch_request_response import read_launch_request
    from sase.agent.launch_unit import launch_unit_key
    from sase.core.agent_launch_facade import dispatch_fingerprint

    root = admission_dir(bundle)
    launch_beads = {
        logical_id: fields
        for logical_id, fields in read_unit_launch_beads(root).items()
        if fields.get("launch_bead_id") in scope.beads
    }
    if not launch_beads:
        return
    request = read_launch_request(bundle)
    request_id = str(request.get("request_id") or "")
    plan = typed_plan_from_request(request)
    states = read_unit_states(root)
    for unit in plan.units:
        if (
            unit.logical_id not in launch_beads
            or not isinstance(unit.payload, AgentUnitWire)
            or resolve_unit_project(unit, plan.selected_project) != scope.project
        ):
            continue
        state = states.get(unit.logical_id) or {}
        machine = unit.payload.dispatch_target
        standing = _unit_standing(state, machine)
        if standing is None:
            continue
        fingerprint = dispatch_fingerprint(
            plan.content_digest, unit.logical_id, unit.payload
        )
        yield LaunchFacts(
            key=(
                str(state["artifacts_dir"])
                if standing[0] == "starting"
                else f"launch:{request_id}:{unit.logical_id}"
            ),
            name=unit.payload.identity or unit.logical_id,
            project=scope.project,
            state=standing[0],
            bundle_dir=bundle,
            unit=launch_unit_key(request_id, unit.logical_id, fingerprint),
            launch_bead=launch_beads[unit.logical_id],
            standing=standing[1],
            machine=machine if _was_sent_away(state, machine) else None,
        )


def _unit_standing(
    state: Mapping[str, Any], machine: str | None
) -> tuple[AgentState, str] | None:
    """Return where a unit stands and why, or ``None`` if it does not count."""
    phase = state.get("phase")
    if _was_sent_away(state, machine):
        return "launch", f"it was sent to {machine}"
    if phase == "cancelled":
        return "ended", str(state.get("message") or "it was canceled")
    if _was_launched(state):
        booting = _is_booting_runner(state)
        return ("starting", "its runner is starting") if booting else None
    if phase in TERMINAL_PHASES:
        return None
    if phase == "dispatching":
        return "launch", "it is being handed to a runner"
    return "launch", "it waits in the launch queue"


def _was_launched(state: Mapping[str, Any]) -> bool:
    """Return whether the journal, or the receipt written before it, says so."""
    phase = state.get("phase")
    return phase == "launched" or (
        phase == "dispatching" and bool(state.get("identity"))
    )


def _was_sent_away(state: Mapping[str, Any], machine: str | None) -> bool:
    """Return whether another machine has the unit, or may have it."""
    return machine is not None and (
        _was_launched(state) or bool(state.get("uncertain"))
    )


def _is_booting_runner(state: Mapping[str, Any]) -> bool:
    """Return whether a spawned runner has yet to write its metadata.

    The runner makes its turn directory itself, so before that only the launch
    receipt knows about it.
    """
    from sase.agent.names import is_process_alive

    directory = state.get("artifacts_dir")
    return (
        isinstance(directory, str)
        and not (Path(directory) / "agent_meta.json").exists()
        and is_process_alive(dict(state), Path(directory))
    )


__all__ = ["LaunchFacts", "cancel_launch", "read_launches"]
