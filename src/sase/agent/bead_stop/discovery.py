"""Find every turn that may work for a set of canceled beads.

The turn directories on disk decide what exists. The artifact index only says
which of them cannot matter, so a missing, stale or empty index costs reads
and never hides a turn.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from sase.agent.bead_stop.scope import BeadScope
from sase.agent.bead_stop.turn_facts import (
    ProjectMarkers,
    TurnFacts,
    TurnUnreadableError,
    hand_over_shared_processes,
    is_booting_dir,
    read_turn,
)

#: A turn's metadata cannot name a bead before the bead existed. The bead may
#: come from a machine whose clock is off, so leave a day.
_CLOCK_SLACK_SECONDS = 86_400.0

#: The most turns one look reads. Only a host with no usable index and years of
#: turns gets here, and the look then reports itself as incomplete.
_MAX_TURN_READS = 5_000

_INDEX_COLUMNS = (
    "artifact_dir",
    "launch_bead_id",
    "has_done_marker",
    "done_sig",
    "agent_clan",
    "agent_clan_generation",
)


@dataclass(frozen=True, slots=True)
class _Discovery:
    """The turns that were read, and what could not be."""

    turns: Mapping[str, TurnFacts]
    known_dirs: frozenset[str]
    """Every turn directory that had metadata by then. A later one is new."""

    gaps: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class _IndexRow:
    launch_bead_id: str | None
    done: bool
    done_at: float | None
    clan: tuple[str, str] | None


def discover_turns(scope: BeadScope) -> _Discovery:
    """Read every turn that may work for a bead in *scope*.

    A settled turn from before launch beads were recorded is read only if it
    ended around the cancel or later, which is when its commit can matter.
    Raises ``OSError`` when the project's claims or hijacks cannot be read.
    """
    markers = ProjectMarkers(scope.project)
    paths = turn_dirs(scope.project)
    rows = _index_rows(paths)
    gaps = []
    wanted, booting = _candidates(scope, paths, rows or {}, markers)
    if booting:
        gaps.append("a new turn has not said yet which bead it works for")
    if len(wanted) > _MAX_TURN_READS:
        wanted = sorted(wanted, key=os.path.basename)[-_MAX_TURN_READS:]
        gaps.append(f"only the newest {_MAX_TURN_READS} turns were read")

    turns: dict[str, TurnFacts] = {}
    _read_into(turns, wanted, markers, gaps)
    clans = {
        turn.clan
        for turn in turns.values()
        if turn.clan and not turn.settled and not turn.names_a_bead
    }
    if clans:
        if rows is None:
            gaps.append("the other members of an older clan could not be looked up")
        members = [path for path, row in (rows or {}).items() if row.clan in clans]
        _read_into(turns, members, markers, gaps)

    handed_over = hand_over_shared_processes(turns.values())
    return _Discovery(
        turns={turn.identity.artifacts_dir: turn for turn in handed_over},
        known_dirs=frozenset(paths) - booting,
        gaps=tuple(gaps),
    )


def turn_dirs(project: str) -> list[str]:
    """Return the directory of every turn in *project*, oldest first."""
    from sase.core.agent_artifact_paths import iter_agent_artifact_dirs

    return [str(path) for path in iter_agent_artifact_dirs(project)]


def _candidates(
    scope: BeadScope,
    paths: Iterable[str],
    rows: Mapping[str, _IndexRow],
    markers: ProjectMarkers,
) -> tuple[list[str], frozenset[str]]:
    """Return the turns to read, and the new ones that have no metadata yet.

    A host collects thousands of turns that never recorded their end. One from
    before launch beads were recorded is left out if neither its own metadata nor
    that of its clan names a bead in *scope*.
    """
    named = [bead_id.encode() for bead_id in scope.beads]
    unnamed: dict[str, tuple[str, str]] = {}
    claimed = {claim.artifacts_timestamp for claim in markers.claims}
    named_after = _with_slack(scope.created_at())
    ended_after = max(named_after, _with_slack(scope.canceled_at()))
    wanted = []
    booting = set()
    for path in paths:
        row = rows.get(path)
        if os.path.basename(path) not in claimed and row is not None:
            if row.launch_bead_id is not None:
                if row.launch_bead_id in scope.beads:
                    wanted.append(path)
                continue
            if row.done and row.done_at is not None and row.done_at < ended_after:
                continue
        try:
            written_at = os.stat(os.path.join(path, "agent_meta.json")).st_mtime
        except FileNotFoundError:
            if is_booting_dir(path):
                booting.add(path)
            continue
        except OSError:
            # Reading it fails the same way and reports why.
            written_at = named_after
        if written_at < named_after:
            continue
        unclaimed = os.path.basename(path) not in claimed
        if row is not None and unclaimed and not _mentions(path, named):
            if row.clan is not None:
                unnamed[path] = row.clan
            continue
        wanted.append(path)
    asked = set(unnamed.values())
    clans = {
        row.clan
        for path, row in rows.items()
        if row.clan in asked and path not in unnamed and _mentions(path, named)
    }
    wanted.extend(path for path, clan in unnamed.items() if clan in clans)
    return wanted, frozenset(booting)


def _mentions(path: str, bead_ids: Iterable[bytes]) -> bool:
    """Return whether a turn's metadata may name one of *bead_ids*.

    A plain search, because parsing thousands of files takes seconds.
    """
    try:
        with open(os.path.join(path, "agent_meta.json"), "rb") as file:
            text = file.read()
    except OSError:
        # Reading the turn fails the same way and reports why.
        return True
    return any(bead_id in text for bead_id in bead_ids)


def _index_rows(paths: Iterable[str]) -> dict[str, _IndexRow] | None:
    """Return the index's row for each of *paths*, or ``None`` without an index."""
    from sase.core.agent_scan_facade import (
        default_agent_artifact_index_path,
        load_agent_artifact_index_projection,
    )
    from sase.core.agent_scan_wire import AGENT_ARTIFACT_INDEX_SCHEMA_VERSION

    index_path = default_agent_artifact_index_path()
    if not index_path.is_file():
        return None
    try:
        payload = load_agent_artifact_index_projection(index_path, _INDEX_COLUMNS)
    except Exception:  # noqa: BLE001 - the turns themselves are read instead.
        return None
    if payload.get("schema_version") != AGENT_ARTIFACT_INDEX_SCHEMA_VERSION:
        return None
    wanted = set(paths)
    return {
        path: _IndexRow(
            launch_bead_id=launch_bead_id or None,
            done=bool(done),
            done_at=_signature_time(done_signature),
            clan=(clan, generation) if clan and generation else None,
        )
        for path, launch_bead_id, done, done_signature, clan, generation in (
            payload["rows"]
        )
        if path in wanted
    }


def _read_into(
    turns: dict[str, TurnFacts],
    paths: Iterable[str],
    markers: ProjectMarkers,
    gaps: list[str],
) -> None:
    for path in paths:
        if path in turns:
            continue
        try:
            turn = read_turn(path, markers)
        except TurnUnreadableError as exc:
            gaps.append(str(exc))
            continue
        # An imported copy of another machine's turn has no process here.
        if turn is not None and not turn.meta.get("imported_source_owner"):
            turns[path] = turn


def _signature_time(signature: Any) -> float | None:
    """Return the modification time in an index signature, ``size:sec:nsec``."""
    parts = signature.split(":") if isinstance(signature, str) else []
    try:
        return float(parts[1])
    except (IndexError, ValueError):
        return None


def _with_slack(moment: float | None) -> float:
    return 0.0 if moment is None else moment - _CLOCK_SLACK_SECONDS


__all__ = ["discover_turns", "turn_dirs"]
