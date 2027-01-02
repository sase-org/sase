"""Which bead a note reaches, or a card shows, for a selected Agents-tab row.

The footer asks this while a key is pressed, so nothing here reads a file.

A wrong bead can stop another agent's monitor. The loader links a row to any
agent that started in the same second, even one of another project, so a link
alone proves nothing here. A row belongs to an agent only when both record the
same project and session, or the same project and workflow.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Hashable, Sequence
from dataclasses import dataclass
from functools import cached_property

from sase.agent.bead_display import derive_agent_bead_id_from_name
from sase.plan_chain import agent_session_base

from ._agent_clan_members import clan_members
from ._agent_stranded_cache import stranded_project_key_for_agent
from .agent import Agent
from .agent_bead import cached_bead_display


@dataclass(frozen=True, slots=True)
class RowBead:
    """A bead, with the key of the project whose store holds it."""

    project: str
    bead_id: str


@dataclass(frozen=True, slots=True)
class BeadToView:
    """The bead to show for a row, and one line that says why it is this one."""

    bead: RowBead
    why: str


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
        return _nothing_selected()
    if _is_away(row):
        return NoRowBead(
            f"{_where(row)} To add a note, "
            f'run `sase bead note {_likely_bead_id(row)} "<note>"` there.'
        )
    sessions = _LocalSessions(rows)
    found = _assigned_bead(row, sessions)
    if found is not None:
        return found
    lineage, gap = sessions.lineage(row)
    if gap is not None:
        return NoRowBead(gap)
    clan = _clan_of(lineage[-1], rows)
    clan_bead = None if clan is None else _clan_bead(clan, sessions)
    reason = f"{_name(row)} follows no bead."
    if isinstance(clan_bead, RowBead):
        reason += f" Select its clan to add a note to {clan_bead.bead_id}."
    return NoRowBead(reason)


def bead_to_view(row: Agent | None, rows: Sequence[Agent]) -> BeadToView | NoRowBead:
    """Return the bead to show for the selected *row*, and why it is that one.

    Where :func:`bead_for_row` has a bead, this is the same bead. Reading the
    wrong bead does no harm, so a row without one also gets the bead it was
    launched for, or else the one its clan works on.
    """
    if row is None:
        return _nothing_selected()
    if _is_away(row):
        return NoRowBead(
            f"{_where(row)} Run `sase bead show {_likely_bead_id(row)}` there."
        )
    sessions = _LocalSessions(rows)
    found = _assigned_bead(row, sessions)
    if isinstance(found, NoRowBead):
        return found
    if found is not None:
        return BeadToView(found, f"{_name(row)} works on this bead")

    # A turn whose parent is unknown still records some of this itself.
    lineage, gap = sessions.lineage(row)
    for turn in lineage:
        if turn.launch_bead_id:
            return BeadToView(
                RowBead(_project(turn), turn.launch_bead_id),
                f"{_name(row)} was launched for this bead",
            )
    clan = next((clan for turn in lineage if (clan := _clan_of(turn, rows))), None)
    clan_bead = None if clan is None else _clan_bead(clan, sessions)
    if clan is not None and isinstance(clan_bead, RowBead):
        return BeadToView(
            clan_bead,
            f"{_name(row)} is in clan {_name(clan)}, which works on this bead",
        )
    return NoRowBead(gap or f"{_name(row)} follows no bead.")


def _nothing_selected() -> NoRowBead:
    return NoRowBead("Select an agent first.")


def _assigned_bead(row: Agent, sessions: _LocalSessions) -> RowBead | NoRowBead | None:
    """Return the bead a local *row* works on, or why SASE cannot choose one.

    ``None`` means that the row's agent records no bead. A clan always answers.
    """
    if row.is_clan_container:
        return _clan_bead(row, sessions)
    beads = sessions.beads(row)
    if len(beads) > 1:
        return NoRowBead(
            f"The turns of {_name(row)} follow different beads. Select one turn."
        )
    return beads.pop() if beads else None


# Start times repeat across projects, so a project is always part of the key.
_RowIndex = defaultdict[tuple[str, str | None], list[Agent]]


class _LocalSessions:
    """The agents on this machine, each with the rows that prove they are its own."""

    def __init__(self, rows: Sequence[Agent]) -> None:
        self._rows = [
            row
            for row in rows
            if not row.is_clan_container and not row.fleet_origin_alias
        ]

    def beads(self, row: Agent) -> set[RowBead]:
        """Return the bead of the agent *row* belongs to; more than one is unclear."""
        if own := _recorded_bead(row):
            return {own}
        lineage, gap = self.lineage(row)
        for parent in lineage:
            # The turn that started this one is closer to it than a sibling is.
            if bead := _recorded_bead(parent):
                return {bead}
        turns = lineage if gap else [*lineage, *self.turns(lineage[-1])]
        return {bead for turn in turns if (bead := _recorded_bead(turn))} or {
            bead for turn in turns if (bead := _named_bead(turn))
        }

    def lineage(self, row: Agent) -> tuple[list[Agent], str | None]:
        """Return *row* and its parents, then why the last one's parent is unknown."""
        lineage = [row]
        seen = {_row_key(row)}
        while lineage[-1].parent_timestamp:
            parents = self._parents(lineage[-1])
            if not parents:
                return lineage, (
                    f"{_name(row)} belongs to an agent that is not loaded, "
                    "so its bead is unknown."
                )
            if len(parents) > 1:
                return lineage, (
                    f"{_name(row)} could belong to more than one agent. "
                    "Select the agent itself."
                )
            if _row_key(parents[0]) in seen:
                break
            seen.add(_row_key(parents[0]))
            lineage.append(parents[0])
        return lineage, None

    def turns(self, root: Agent) -> list[Agent]:
        """Return every row whose only possible parents lead to *root*."""
        found: list[Agent] = []
        seen = {_row_key(root)}
        pending = [root]
        while pending:
            parent = pending.pop()
            for row in (
                *self._rows_by_parent[_project(parent), parent.raw_suffix],
                # Some steps are only linked, never listed.
                *parent.runtime_children,
                *parent.followup_agents,
            ):
                # Agents that ran side by side under one name do not share a bead.
                if row.agent_session_parallel or row.fleet_origin_alias:
                    continue
                if _row_key(row) in seen:
                    continue
                if [_row_key(owner) for owner in self._parents(row)] == [
                    _row_key(parent)
                ]:
                    seen.add(_row_key(row))
                    found.append(row)
                    pending.append(row)
        return found

    def _parents(self, row: Agent) -> list[Agent]:
        parents = [
            other
            for other in self._rows_by_start[_project(row), row.parent_timestamp]
            if _is_parent(other, row)
        ]
        # A session's first turn can share its suffix with the session. It then
        # names that suffix as its own parent too, so the session is the parent.
        return [
            parent for parent in parents if parent.parent_timestamp != parent.raw_suffix
        ] or parents

    @cached_property
    def _rows_by_start(self) -> _RowIndex:
        return self._index("raw_suffix")

    @cached_property
    def _rows_by_parent(self) -> _RowIndex:
        return self._index("parent_timestamp")

    def _index(self, field: str) -> _RowIndex:
        index: _RowIndex = defaultdict(list)
        for row in self._rows:
            if value := getattr(row, field):
                index[_project(row), value].append(row)
        return index


def _is_parent(other: Agent, row: Agent) -> bool:
    """Return whether *other*, which started when *row*'s parent did, is that parent."""
    session = _session(row)
    if session is not None and session == _session(other):
        return True
    return (
        row.is_workflow_step_child
        and not other.is_workflow_step_child
        and row.parent_workflow == (other.workflow or other.agent_name)
    )


def _session(row: Agent) -> Hashable | None:
    """Return what names *row*'s session within its project."""
    name = row.agent_session or (
        agent_session_base(row.agent_name, agent_clan=row.agent_clan) or row.agent_name
    )
    return (name, row.imported_source_owner) if name else None


def _row_key(row: Agent) -> Hashable:
    return _project(row), row.identity, row.agent_name, row.workflow


def _recorded_bead(turn: Agent) -> RowBead | None:
    bead_id = turn.phase_bead_id or turn.bead_id
    return RowBead(_project(turn), bead_id) if bead_id else None


def _named_bead(turn: Agent) -> RowBead | None:
    """Return the bead in the name of a row from before SASE recorded the bead.

    Any agent can have such a name, so the bead must be known to exist.
    """
    bead_id = derive_agent_bead_id_from_name(_recorded_name(turn))
    if bead_id and isinstance(cached_bead_display(turn), str):
        return RowBead(_project(turn), bead_id)
    return None


def _clan_bead(clan: Agent, sessions: _LocalSessions) -> RowBead | NoRowBead:
    """Return the epic a clan works on, or the one bead its agents share."""
    # Agents on other machines do not carry their bead here.
    local = [member for member in clan_members(clan) if not member.fleet_origin_alias]
    # The epic comes first: a clan with one loaded phase shares that phase.
    beads = {
        RowBead(_project(turn), turn.epic_bead_id)
        for member in local
        for turn in (member, *sessions.turns(member))
        if turn.phase_bead_id and turn.epic_bead_id
    } or {bead for member in local for bead in sessions.beads(member)}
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


def _project(row: Agent) -> str:
    return stranded_project_key_for_agent(row) or ""


def _is_away(row: Agent) -> bool:
    """Return whether *row*, or every agent of a clan, is on another machine."""
    if not row.is_clan_container:
        return bool(row.fleet_origin_alias)
    members = clan_members(row)
    return bool(members) and all(member.fleet_origin_alias for member in members)


def _where(row: Agent) -> str:
    return f"{_name(row)} is on {row.fleet_origin_alias or 'other machines'}."


def _likely_bead_id(row: Agent) -> str:
    return derive_agent_bead_id_from_name(_recorded_name(row)) or "<bead>"


def _recorded_name(row: Agent) -> str | None:
    return row.presented_agent_name or row.agent_name


def _name(row: Agent) -> str:
    # Not ``display_name``: that can be a project's directory key.
    return _recorded_name(row) or "This row"


__all__ = ["BeadToView", "NoRowBead", "RowBead", "bead_for_row", "bead_to_view"]
