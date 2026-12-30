"""Refuse to start a turn whose launch bead a person canceled.

Every automatic start asks here first: a spawned agent, a follow-up, a staged
handoff, a retry, a released wait, a recovery. The canceled bead is the only
stop order, and ``bead/cancel`` in ``sase-core`` decides what it covers.

A bead store that cannot be read allows the start. The repeating job that stops
a canceled bead's agents catches whatever that lets through.

A launch a person makes on purpose after the cancel records the close it knew
about (see :mod:`sase.agent.launch_bead`), so the rule leaves it alone.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.agent.start_refusal import StartRefusedError

#: The ``done.json`` outcome of a turn whose start was refused. A canceled queue
#: entry records the same one, so it shows as STOPPED and not as a failure, and
#: nothing restarts or escalates it.
CANCELED_START_OUTCOME = "stopped"

_FACT_FIELDS = (
    "launch_bead_id",
    "launch_bead_close_event",
    "bead_id",
    "epic_bead_id",
)

_logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CanceledBead:
    """The cancel that covers one start."""

    bead_id: str
    canceled_bead_id: str
    close_event_id: str

    @property
    def reason(self) -> str:
        """Say which bead was canceled, for the turn that did not start."""
        work = "it" if self.bead_id == self.canceled_bead_id else self.bead_id
        return (
            f"{canceled_bead_reason(self.canceled_bead_id)}, "
            f"so nothing new starts for {work}"
        )


class BeadCanceledError(StartRefusedError):
    """A start was refused because a person canceled the bead behind it."""

    loop_outcome = CANCELED_START_OUTCOME

    def __init__(self, canceled: CanceledBead) -> None:
        super().__init__(canceled.reason)
        self.canceled = canceled


def cancel_stops_agents() -> bool:
    """Return ``bead.cancel.stops_agents`` from the merged config.

    A missing or malformed value means ``False``, so a typo in the config
    cannot stop anybody's agents.
    """
    from sase.config import load_merged_config

    try:
        merged: object = load_merged_config()
    except Exception:  # noqa: BLE001 - see the docstring.
        return False
    bead = merged.get("bead") if isinstance(merged, dict) else None
    cancel = bead.get("cancel") if isinstance(bead, dict) else None
    return isinstance(cancel, dict) and cancel.get("stops_agents") is True


def canceled_start(
    artifacts_dir: str | Path, *, beads_dir: Path | None = None
) -> CanceledBead | None:
    """Return the cancel that forbids continuing the turn in *artifacts_dir*.

    Pass *beads_dir* to read another store than the project's usual one.
    """
    from sase.axe.agent_meta import read_live_agent_meta
    from sase.finalizers.commit_expectation_facts import project_name_for_artifacts_dir

    meta = read_live_agent_meta(artifacts_dir)
    if not _bead_of(meta):
        return None
    project = project_name_for_artifacts_dir(artifacts_dir)
    return _canceled_launch(project, meta, beads_dir=beads_dir)


def refuse_canceled_start(artifacts_dir: str | Path) -> None:
    """Raise :class:`BeadCanceledError` when :func:`canceled_start` finds one."""
    canceled = canceled_start(artifacts_dir)
    if canceled is not None:
        raise BeadCanceledError(canceled)


def refuse_canceled_spawn(
    project: str,
    env: Mapping[str, str] | None,
    predecessor_artifacts_dir: str | None,
) -> None:
    """Refuse to spawn an agent that *env* or its predecessor ties to the bead.

    A turn launched before launch beads were recorded passes none on, so its
    own metadata answers for the agent that would continue it.
    """
    from sase.agent.launch_bead import launch_bead_fields_from_env

    fields = launch_bead_fields_from_env(env or {})
    if fields:
        canceled = _canceled_launch(project, fields)
    elif predecessor_artifacts_dir:
        canceled = canceled_start(predecessor_artifacts_dir)
    else:
        return
    if canceled is not None:
        raise BeadCanceledError(canceled)


def _canceled_launch(
    project: str | None, fields: Mapping[str, Any], *, beads_dir: Path | None = None
) -> CanceledBead | None:
    """Return the cancel that covers a launch that recorded *fields*."""
    launches = {"launch": fields}
    return canceled_launches(project, launches, beads_dir=beads_dir).get("launch")


def canceled_launches(
    project: str | None,
    launches: Mapping[str, Mapping[str, Any]],
    *,
    beads_dir: Path | None = None,
) -> dict[str, CanceledBead]:
    """Return the cancel over each of *launches* that has one.

    Each launch is given by the fields it recorded. Pass *beads_dir* to read
    another store than the project's usual one.
    """
    if not project or not cancel_stops_agents():
        return {}
    if beads_dir is None:
        from sase.bead.store_locator import canonical_beads_dir_for_project

        try:
            beads_dir = canonical_beads_dir_for_project(project)
        except Exception:  # noqa: BLE001 - see the module docstring.
            _logger.warning(
                "Could not find the bead store of %s", project, exc_info=True
            )
    return {} if beads_dir is None else _canceled_in_store(beads_dir, launches)


def canceled_work(project: str, bead_id: str) -> CanceledBead | None:
    """Return the cancel that forbids starting anything new for *bead_id*."""
    return _canceled_launch(project, {"launch_bead_id": bead_id})


def canceled_sponsor(
    beads_dir: Path | str, parent_id: str | None, planner_artifacts_dir: str | Path
) -> CanceledBead | None:
    """Return the cancel that forbids launching the epic an agent planned.

    The planner's own bead counts, and so does the epic's parent when that is
    another bead. A planner launched in spite of a cancel passes that on.
    """
    canceled = canceled_start(planner_artifacts_dir)
    if canceled is not None or parent_id is None:
        return canceled
    from sase.agent.launch_bead import known_close_event

    sponsor = {
        "launch_bead_id": parent_id,
        "launch_bead_close_event": known_close_event(planner_artifacts_dir),
    }
    return _canceled_in_store(beads_dir, {parent_id: sponsor}).get(parent_id)


def covering_close_events(
    beads_dir: Path | str, bead_ids: Iterable[str]
) -> dict[str, str]:
    """Return the close event that answers for every cancel over each bead.

    An agent that records it was launched in spite of those cancels. Beads that
    no cancel covers are left out. The rule itself names the events: it reports
    the nearest cancel an agent did not know about, so asking again with that
    one known moves up the lineage until nothing is left.
    """
    wanted = list(dict.fromkeys(bead_ids))
    beads = bead_cancel_facts(beads_dir, wanted)
    known: dict[str, str] = {}
    pending = wanted
    while pending:
        verdicts = bead_cancel_verdicts(
            beads,
            [
                {
                    "key": bead_id,
                    "launch_bead_id": bead_id,
                    "launch_bead_close_event": known.get(bead_id),
                }
                for bead_id in pending
            ],
        )
        uncovered = {
            verdict["key"]: verdict["close_event_id"]
            for verdict in verdicts
            if verdict["verdict"] == "stop"
        }
        known.update(uncovered)
        pending = list(uncovered)
    return known


def accept_canceled_bead(artifacts_dir: str | Path) -> None:
    """Let a person continue the turn in *artifacts_dir* after a cancel.

    Records the cancels in force as known, in the metadata the next turn
    inherits. An agent or a scheduled job asking for the same continuation
    changes nothing, and stays refused.
    """
    from sase.bead.changes.origin import resolve_bead_event_origin

    if resolve_bead_event_origin() != "human":
        return
    from sase.agent.launch_bead import (
        LAUNCH_BEAD_CLOSE_EVENT_FIELD,
        LAUNCH_BEAD_ID_FIELD,
    )
    from sase.axe.agent_meta import read_live_agent_meta
    from sase.core.agent_meta_update import update_agent_meta_locked

    canceled = canceled_start(artifacts_dir)
    if canceled is None:
        return
    from sase.bead.store_locator import canonical_beads_dir_for_project
    from sase.finalizers.commit_expectation_facts import project_name_for_artifacts_dir

    bead_id = _bead_of(read_live_agent_meta(artifacts_dir))
    project = project_name_for_artifacts_dir(artifacts_dir)
    beads_dir = canonical_beads_dir_for_project(project) if project else None
    if beads_dir is None or bead_id is None:
        return
    event = covering_close_events(beads_dir, [bead_id]).get(bead_id)
    if event is None:
        return
    fields = {LAUNCH_BEAD_ID_FIELD: bead_id, LAUNCH_BEAD_CLOSE_EVENT_FIELD: event}
    update_agent_meta_locked(str(artifacts_dir), lambda live: live.update(fields))


def _canceled_in_store(
    beads_dir: Path | str, launches: Mapping[str, Mapping[str, Any]]
) -> dict[str, CanceledBead]:
    if not cancel_stops_agents():
        return {}
    try:
        return covering_cancels(beads_dir, launches)
    except Exception:  # noqa: BLE001 - see the module docstring.
        _logger.warning(
            "Could not read whether %s was canceled in %s; starting anyway",
            ", ".join(filter(None, map(_bead_of, launches.values()))),
            beads_dir,
            exc_info=True,
        )
        return {}


def covering_cancels(
    beads_dir: Path | str, launches: Mapping[str, Mapping[str, Any]]
) -> dict[str, CanceledBead]:
    """Return the cancel over each of *launches* that has one, whatever the config.

    Raises when the store cannot be read, so that a caller who must not miss a
    cancel does not take that for an answer.
    """
    beads = {key: _bead_of(facts) for key, facts in launches.items()}
    bead_ids = list(dict.fromkeys(bead_id for bead_id in beads.values() if bead_id))
    if not bead_ids:
        return {}
    agents = [
        {"key": key, **{field: facts.get(field) for field in _FACT_FIELDS}}
        for key, facts in launches.items()
        if beads[key]
    ]
    verdicts = bead_cancel_verdicts(bead_cancel_facts(beads_dir, bead_ids), agents)
    return {
        str(verdict["key"]): CanceledBead(
            bead_id=str(verdict["bead_id"]),
            canceled_bead_id=str(verdict["canceled_bead_id"]),
            close_event_id=str(verdict["close_event_id"]),
        )
        for verdict in verdicts
        if verdict["verdict"] == "stop"
    }


def canceled_bead_reason(bead_id: str) -> str:
    """Return the words that say something ended because *bead_id* was canceled."""
    return f"bead {bead_id} was canceled"


def names_canceled_bead(reason: object, bead_id: str) -> bool:
    """Return whether *reason* says a turn ended because *bead_id* was canceled.

    Matches :func:`canceled_bead_reason`, which every reason for such an ending
    contains.
    """
    return isinstance(reason, str) and canceled_bead_reason(bead_id) in reason


def bead_cancel_facts(beads_dir: Path | str, bead_ids: list[str]) -> Any:
    """Return how each bead and all of its ancestors are closed, from the core.

    Takes full bead IDs and leaves out unknown ones. Naming one makes the core
    read the whole store, so ask only for beads that exist. Raises
    ``ValueError`` when the store cannot be read.
    """
    from sase.core.rust import require_rust_binding

    return require_rust_binding("bead_cancel_facts")(str(beads_dir), bead_ids)


def bead_cancel_verdicts(
    beads: Any, agents: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Return the core's verdict for each of *agents*, in order.

    *beads* comes from :func:`bead_cancel_facts`. A turn launched before launch
    beads were recorded is matched through its clan, so pass every member of
    that clan generation with it, settled ones included.
    """
    from sase.core.rust import require_rust_binding

    return list(
        require_rust_binding("bead_cancel_verdicts")({"beads": beads, "agents": agents})
    )


def _bead_of(facts: Mapping[str, Any]) -> str | None:
    """Return the bead a turn works for, by the core rule's own order."""
    for field in ("launch_bead_id", "bead_id"):
        value = facts.get(field)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


__all__ = [
    "CANCELED_START_OUTCOME",
    "BeadCanceledError",
    "CanceledBead",
    "accept_canceled_bead",
    "bead_cancel_facts",
    "bead_cancel_verdicts",
    "cancel_stops_agents",
    "canceled_bead_reason",
    "canceled_launches",
    "canceled_sponsor",
    "canceled_start",
    "canceled_work",
    "covering_cancels",
    "covering_close_events",
    "names_canceled_bead",
    "refuse_canceled_spawn",
    "refuse_canceled_start",
]
