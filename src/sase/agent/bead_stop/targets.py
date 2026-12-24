"""The exact turns a cancel covers, and a fresh verdict before acting on one.

Every stop path starts from :func:`find_targets` and calls
:func:`recheck_target` right before each effect. The core rule gives both
answers; this module only collects the facts and keeps the answer to the beads
that were asked about.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from sase.agent import bead_cancel
from sase.agent.bead_stop.discovery import discover_turns, turn_dirs
from sase.agent.bead_stop.epic_launches import (
    EpicLaunchFacts,
    EpicSponsor,
    read_epic_launches,
)
from sase.agent.bead_stop.launches import LaunchFacts, read_launches
from sase.agent.bead_stop.report import ElsewhereAgent
from sase.agent.bead_stop.scope import BeadScope, BeadScopeError, load_bead_scope
from sase.agent.bead_stop.turn_facts import (
    ProjectMarkers,
    TurnFacts,
    TurnUnreadableError,
    read_turn,
)
from sase.agent.launch_unit import LAUNCH_UNIT_FIELD

type VerdictKind = Literal["stop", "let_finish", "leave_alone", "not_covered"]

_logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class _CancelVerdict:
    """The core rule's answer for one turn."""

    kind: VerdictKind
    reason: str | None = None
    bead_id: str | None = None
    canceled_bead_id: str | None = None
    close_event_id: str | None = None


@dataclass(frozen=True, slots=True)
class TurnTarget:
    """One exact turn, the verdict on it, and what is needed to ask again."""

    turn: TurnFacts
    verdict: _CancelVerdict
    beads_dir: Path = field(repr=False)
    witnesses: tuple[str, ...] = field(default=(), repr=False)
    """The turns of an older clan that say which bead this one works for."""

    known_dirs: frozenset[str] = field(default=frozenset(), repr=False)


@dataclass(frozen=True, slots=True)
class LaunchTarget:
    """One queued launch and the verdict on it."""

    launch: LaunchFacts
    verdict: _CancelVerdict
    beads_dir: Path = field(repr=False)


@dataclass(frozen=True, slots=True)
class EpicLaunchTarget:
    """One epic that is being created, and the verdict that covers it.

    Nothing may interrupt it. Its agents show up once the epic is there.
    """

    launch: EpicLaunchFacts
    verdict: _CancelVerdict


@dataclass(frozen=True, slots=True)
class TargetScan:
    """Every turn and queued launch the cancel covers or exempts.

    ``gaps`` says why any may be missing.
    """

    targets: tuple[TurnTarget, ...] = ()
    launches: tuple[LaunchTarget, ...] = ()
    epic_launches: tuple[EpicLaunchTarget, ...] = ()
    elsewhere: tuple[ElsewhereAgent, ...] = ()
    gaps: tuple[str, ...] = ()
    scope: BeadScope | None = field(default=None, repr=False)
    """The beads that were asked about, if any of them is canceled."""


@dataclass(frozen=True, slots=True)
class _TargetRecheck:
    """Whether a target is still the turn that was found.

    - ``current``: it is, and ``target`` has fresh facts and a fresh verdict.
      Only a ``stop`` verdict allows a signal.
    - ``replaced``: something else occupies it now, so look for turns again.
    - ``unknown``: it could not be checked, so nothing may be done to it.
    """

    status: Literal["current", "replaced", "unknown"]
    target: TurnTarget | None = None
    reason: str | None = None


def find_targets(
    project: str,
    bead_ids: Iterable[str],
    *,
    beads_dir: Path | None = None,
    as_if_canceled: bool = False,
) -> TargetScan:
    """Find the turns and launches behind *bead_ids* and every bead below them.

    Reads only: it signals nothing and writes nothing. Turns of other beads
    that had to be read are left out, even if another cancel covers them.

    *as_if_canceled* asks whom a cancel of *bead_ids* would cover. Such a scan is
    only for showing: :func:`recheck_target` goes by the beads as they are.
    """
    wanted = tuple(bead_ids)
    try:
        scope = load_bead_scope(project, wanted, beads_dir)
        if as_if_canceled:
            scope = scope.as_if_canceled(wanted)
        gaps = tuple(f"{bead_id} is not in the bead store" for bead_id in scope.missing)
        # An open bead covers nobody, so there is no turn worth reading.
        if not scope.canceled_beads():
            return TargetScan(gaps=gaps)
        queued = read_launches(scope)
        # Read before the turns: an epic that is done by then has its agents there.
        creating = read_epic_launches(scope.project)
        found = discover_turns(scope)
        turns = list(found.turns.values())
        launches, sent_away = _judge_launches(scope, queued.launches, found.turns)
        targets = tuple(
            TurnTarget(
                turn=turn,
                verdict=verdict,
                beads_dir=scope.beads_dir,
                witnesses=_witnesses(turn, turns),
                known_dirs=found.known_dirs,
            )
            for turn, verdict in zip(
                turns, _verdicts(scope.close_facts, turns), strict=True
            )
            if verdict.kind != "not_covered" and verdict.bead_id in scope.beads
        )
        return TargetScan(
            targets=tuple(sorted(targets, key=_by_launch)),
            launches=launches,
            epic_launches=_judge_epic_launches(scope, creating.launches, turns),
            elsewhere=tuple(dict.fromkeys((*scope.elsewhere(), *sent_away))),
            gaps=gaps + queued.gaps + creating.gaps + found.gaps,
            scope=scope,
        )
    except BeadScopeError as exc:
        return TargetScan(gaps=(str(exc),))
    except Exception as exc:  # noqa: BLE001 - a failed look proves nothing.
        _logger.warning("Could not look for the agents of %s", project, exc_info=True)
        return TargetScan(gaps=(f"the agents could not be looked up: {exc}",))


def recheck_target(target: TurnTarget) -> _TargetRecheck:
    """Read *target* again and ask the core rule about it as it is now.

    Call this right before each effect. A reopened bead, a fresh cancel, a
    hijack and a turn that started to finish all show up in the new verdict.
    It never looks for the turn anywhere else, and never by name.
    """
    if not bead_cancel.cancel_stops_agents():
        return _TargetRecheck("unknown", reason="canceling a bead stops no agents")
    identity = target.turn.identity
    try:
        markers = ProjectMarkers(identity.project)
        turn = read_turn(identity.artifacts_dir, markers)
        if turn is None or not identity.still_holds(turn.identity):
            return _TargetRecheck("replaced", reason="another turn occupies it now")
        if turn.alive and not turn.settled and _carried_on(target, markers):
            return _TargetRecheck("replaced", reason="a later turn carries it on")
        witnesses = [
            witness
            for path in target.witnesses
            if (witness := read_turn(path, markers)) is not None
        ]
        bead_id = target.verdict.bead_id
        close_facts = bead_cancel.bead_cancel_facts(
            target.beads_dir, [bead_id] if bead_id else []
        )
        [verdict, *_others] = _verdicts(close_facts, [turn, *witnesses])
    except TurnUnreadableError as exc:
        return _TargetRecheck("unknown", reason=str(exc))
    except Exception as exc:  # noqa: BLE001 - any doubt means nothing is done.
        return _TargetRecheck(
            "unknown", reason=f"the cancel could not be checked again: {exc}"
        )
    return _TargetRecheck("current", replace(target, turn=turn, verdict=verdict))


def _judge_launches(
    scope: BeadScope,
    launches: Iterable[LaunchFacts],
    turns: Mapping[str, TurnFacts],
) -> tuple[tuple[LaunchTarget, ...], tuple[ElsewhereAgent, ...]]:
    """Return the launches a cancel covers or exempts, and those sent away.

    A launch whose runner is among *turns* is left out. That also settles a
    dispatch that broke off before anyone recorded how it went.
    """
    running = {turn.meta.get(LAUNCH_UNIT_FIELD) for turn in turns.values()}
    waiting = [
        launch
        for launch in launches
        if launch.unit not in running and launch.key not in turns
    ]
    targets = []
    sent_away = []
    for launch, verdict in zip(
        waiting, _verdicts(scope.close_facts, waiting), strict=True
    ):
        if verdict.kind == "not_covered":
            continue
        if launch.machine is None:
            targets.append(LaunchTarget(launch, verdict, scope.beads_dir))
        elif verdict.kind == "stop":
            sent_away.append(
                ElsewhereAgent(launch.name, launch.machine, verdict.bead_id or "")
            )
    return tuple(targets), tuple(sent_away)


def _judge_epic_launches(
    scope: BeadScope, launches: Iterable[EpicLaunchFacts], turns: Sequence[TurnFacts]
) -> tuple[EpicLaunchTarget, ...]:
    """Return the epics being created that a cancel in *scope* covers."""
    targets = []
    for launch in launches:
        # The turns speak for a planner that only its clan ties to a bead.
        verdicts = _verdicts(scope.close_facts, [*launch.sponsors, *turns])
        for verdict in verdicts[: len(launch.sponsors)]:
            if verdict.kind == "stop" and verdict.bead_id in scope.beads:
                targets.append(EpicLaunchTarget(launch, verdict))
                break
    return tuple(targets)


def _carried_on(target: TurnTarget, markers: ProjectMarkers) -> bool:
    """Return whether a turn that is new since the scan runs in the same process."""
    identity = target.turn.identity
    for path in turn_dirs(identity.project):
        if path in target.known_dirs:
            continue
        later = read_turn(path, markers)
        if (
            later is not None
            and later.identity.timestamp > identity.timestamp
            and later.identity.pid == identity.pid
            and later.identity.process_identity == identity.process_identity
        ):
            return True
    return False


def _witnesses(turn: TurnFacts, turns: Iterable[TurnFacts]) -> tuple[str, ...]:
    if turn.names_a_bead or turn.clan is None:
        return ()
    return tuple(
        other.identity.artifacts_dir
        for other in turns
        if other.clan == turn.clan and other is not turn
    )


def _verdicts(
    close_facts: Any, agents: Sequence[TurnFacts | LaunchFacts | EpicSponsor]
) -> list[_CancelVerdict]:
    return [
        _verdict(raw)
        for raw in bead_cancel.bead_cancel_verdicts(
            close_facts, [agent.for_core() for agent in agents]
        )
    ]


def _verdict(raw: Mapping[str, Any]) -> _CancelVerdict:
    return _CancelVerdict(
        kind=raw["verdict"],
        reason=raw["reason"],
        bead_id=raw["bead_id"],
        canceled_bead_id=raw["canceled_bead_id"],
        close_event_id=raw["close_event_id"],
    )


def _by_launch(target: TurnTarget) -> tuple[str, str]:
    identity = target.turn.identity
    return identity.timestamp, identity.artifacts_dir


__all__ = [
    "EpicLaunchTarget",
    "LaunchTarget",
    "TargetScan",
    "TurnTarget",
    "find_targets",
    "recheck_target",
]
