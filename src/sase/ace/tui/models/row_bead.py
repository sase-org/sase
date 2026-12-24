"""Which bead a note reaches when a person selects an Agents-tab row.

The footer asks this while a key is pressed, so nothing here reads a file.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from sase.agent.bead_display import derive_agent_bead_id_from_name

from ._agent_clan_members import clan_members
from ._agent_session_turns import concrete_agent_session_turn_rows
from ._agent_stranded_cache import stranded_project_key_for_agent
from ._agent_tree_clan import rows_by_suffix
from .agent import Agent
from .agent_bead import cached_bead_display


@dataclass(frozen=True, slots=True)
class RowBead:
    """A bead, with the key of the project whose store holds it."""

    project: str
    bead_id: str


@dataclass(frozen=True, slots=True)
class NoRowBead:
    """Why a row has no bead, in words for the person who selected it."""

    reason: str


def bead_for_row(row: Agent | None, rows: Sequence[Agent]) -> RowBead | NoRowBead:
    """Return the bead that the agent of the selected *row* is assigned.

    *rows* is every loaded row, folded ones included. A bead the agent only
    read, created or launched is another agent's work. That is why a row's own
    ``epic_bead_id`` never counts: SASE also writes it on a planner that
    launched an epic, so the note would reach that epic's land agent.
    """
    if row is None:
        return NoRowBead("Select an agent first.")
    if row.is_clan_container:
        return _clan_bead(row)
    if row.fleet_origin_alias:
        return NoRowBead(_remote_reason(row))

    root = _root_row(row, rows)
    found = _first_bead((row, root, *concrete_agent_session_turn_rows(root)))
    if found is not None:
        return found
    clan = _clan_of(root, rows)
    clan_bead = None if clan is None else _clan_bead(clan)
    reason = f"{_name(row)} follows no bead."
    if isinstance(clan_bead, RowBead):
        reason += f" Select its clan to add a note to {clan_bead.bead_id}."
    return NoRowBead(reason)


def _root_row(row: Agent, rows: Sequence[Agent]) -> Agent:
    """Return the session, or the parent workflow, that *row* belongs to."""
    by_suffix = rows_by_suffix(row for row in rows if not row.fleet_origin_alias)
    seen = {id(row)}
    while row.parent_timestamp:
        parent = by_suffix.get(row.parent_timestamp)
        if parent is None or id(parent) in seen:
            break
        seen.add(id(parent))
        row = parent
    return row


def _first_bead(turns: Sequence[Agent]) -> RowBead | None:
    """Return the bead of one session; its turns never record two different ones."""
    for turn in turns:
        if bead_id := turn.phase_bead_id or turn.bead_id:
            return _row_bead(turn, bead_id)
    for turn in turns:
        # Rows from before SASE recorded the bead: only their name gives it.
        # Any agent can have such a name, so the bead must be known to exist.
        bead_id = derive_agent_bead_id_from_name(_recorded_name(turn))
        if bead_id and isinstance(cached_bead_display(turn), str):
            return _row_bead(turn, bead_id)
    return None


def _clan_bead(clan: Agent) -> RowBead | NoRowBead:
    """Return the epic a clan works on, or the one bead its agents share."""
    members = clan_members(clan)
    # Agents on other machines do not carry their bead here.
    local = [member for member in members if not member.fleet_origin_alias]
    if members and not local:
        return NoRowBead(_remote_reason(clan))
    sessions = [(member, *concrete_agent_session_turn_rows(member)) for member in local]
    # The epic comes first: a clan with one loaded phase shares that phase.
    beads = {
        _row_bead(turn, turn.epic_bead_id)
        for turns in sessions
        for turn in turns
        if turn.phase_bead_id and turn.epic_bead_id
    } or {bead for turns in sessions if (bead := _first_bead(turns)) is not None}
    if len(beads) == 1:
        return beads.pop()
    if beads:
        return NoRowBead(
            f"The agents of {_name(clan)} follow different beads. Select one agent."
        )
    return NoRowBead(f"{_name(clan)} follows no bead.")


def _clan_of(member: Agent, rows: Sequence[Agent]) -> Agent | None:
    if not member.agent_clan:
        return None
    clan = _clan_key(member)
    return next(
        (row for row in rows if row.is_clan_container and _clan_key(row) == clan), None
    )


def _clan_key(row: Agent) -> tuple[str | None, str | None]:
    return row.presented_clan_reference_name(), row.agent_clan_generation


def _row_bead(row: Agent, bead_id: str) -> RowBead:
    return RowBead(stranded_project_key_for_agent(row) or "", bead_id)


def _remote_reason(row: Agent) -> str:
    bead_id = derive_agent_bead_id_from_name(_recorded_name(row)) or "<bead>"
    return (
        f"{_name(row)} is on {row.fleet_origin_alias or 'other machines'}. "
        f'To add a note, run `sase bead note {bead_id} "<note>"` there.'
    )


def _recorded_name(row: Agent) -> str | None:
    return row.presented_agent_name or row.agent_name


def _name(row: Agent) -> str:
    # Not ``display_name``: that can be a project's directory key.
    return _recorded_name(row) or "This row"


__all__ = ["NoRowBead", "RowBead", "bead_for_row"]
