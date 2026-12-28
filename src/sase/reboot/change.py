"""How the saved restart state may change.

Nothing here reads or writes a file. :class:`sase.reboot.store.RebootStore`
hands out a :class:`RebootChange` under its lock and saves the outcome at once,
so the parts of one change are never seen apart.
"""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from sase.core.machine_restart_facade import (
    advance_restart,
    open_restart_for_boot,
    outstanding_agents,
)
from sase.reboot.state import Boot, CarriedAgent, Notice, RebootState, Turn

_KEEP_BOOTS = 32
_KEEP_EARLIER_RECORDS = 8


class RebootChange:
    """One change under way. *state* always shows what it adds up to so far.

    A ``ValueError`` means that the change is refused. Let it leave the block of
    :meth:`~sase.reboot.store.RebootStore.change`, and nothing is saved.
    """

    def __init__(self, state: RebootState) -> None:
        self.state = state

    def begin_restart(self, record: Mapping[str, Any]) -> None:
        """Make *record*, from ``begin_planned_restart``, the newest one."""
        if self.state.has_active_restart:
            raise ValueError(f"restart {self._restart_id()} is still active")
        self.state = _with_new_record(self.state, dict(record), self.state.record)

    def advance(
        self,
        events: Sequence[Mapping[str, Any]],
        *,
        turns: Iterable[Turn] = (),
        at: float | None = None,
    ) -> None:
        """Apply *events* to the restart record, all of them or none.

        *turns* says who the agents are. An agent needs its turn from the first
        event that names it, or a later run could not find it again.
        """
        if self.state.unhandled_boot_ids and _names(events, "settled"):
            raise ValueError("cut-off turns are still being looked for")
        for event in events:
            if event.get("event") == "agent_carried":
                carried = self.state.carried.get(str(event.get("key")))
                if carried is None or event.get("agent") != carried.agent:
                    raise ValueError("the carried restart row has changed")
        record = advance_restart(self._record(), events, at=_time(at))
        agents = record["agents"]
        added = {turn.turn_dir: turn for turn in turns}
        if strangers := sorted(added.keys() - agents.keys()):
            raise ValueError(f"the restart has no agent {', '.join(strangers)}")
        turns_by_key = {**self.state.turns, **added}
        if unknown := sorted(agents.keys() - turns_by_key.keys()):
            raise ValueError(f"no turn is given for {', '.join(unknown)}")
        undecided = _undecided(record)
        self.state = replace(
            self.state,
            record=record,
            turns=turns_by_key,
            carried={
                key: agent
                for key, agent in self.state.carried.items()
                if key not in agents or key in undecided
            },
        )

    def save_scan_position(self, position: Mapping[str, Any]) -> None:
        """Remember where the search for cut-off turns goes on."""
        self.state = replace(self.state, scan_position=dict(position))

    def retire_boots(self, *, at: float | None = None) -> None:
        """Mark the ended boots as handled. Their other agents then stay down.

        Refused until the record has a decision about every agent it lists and
        every carried one. Whether the search saw every turn is for the caller
        to know.
        """
        if not self.state.unhandled_boot_ids:
            return
        if left := sorted({*self.state.carried, *_undecided(self._record())}):
            raise ValueError(f"nothing is decided about {', '.join(left)}")
        now = _time(at)
        *ended, running = self.state.boots
        handled = (b if b.handled_at else replace(b, handled_at=now) for b in ended)
        self.state = replace(self.state, boots=(*handled, running))

    def queue_notice(self, *, at: float | None = None) -> None:
        """Owe the user one summary of this restart, however often this runs."""
        restart_id = self._restart_id()
        if restart_id not in self.state.notices:
            self._set_notice(restart_id, Notice(queued_at=_time(at)))

    def notice_tried(
        self, restart_id: str, *, error: str | None = None, at: float | None = None
    ) -> None:
        """Note an attempt to deliver a summary. No *error* means it arrived."""
        notice = self.state.notices.get(restart_id)
        if notice is None:
            raise ValueError(f"no notice is queued for restart {restart_id}")
        if notice.delivered_at is not None:
            return
        notice = replace(notice, attempts=notice.attempts + 1, error=error)
        if error is None:
            notice = replace(notice, delivered_at=_time(at))
        self._set_notice(restart_id, notice)

    def _set_notice(self, restart_id: str, notice: Notice) -> None:
        notices = {**self.state.notices, restart_id: notice}
        self.state = replace(self.state, notices=notices)

    def _record(self) -> dict[str, Any]:
        if self.state.record is None:
            raise ValueError("this machine has no restart record")
        return self.state.record

    def _restart_id(self) -> str:
        return str(self._record()["restart_id"])


def enter_boot(state: RebootState, boot: Boot) -> RebootState:
    """Return *state* now that the machine is back and runs *boot*.

    The boot that ran before it becomes one to recover from, and the restart
    gets its ID before anybody looks for agents. The ID follows from the boot,
    so a host that dies before this is saved chooses the same one next time.
    """
    if any(known.boot_id == boot.boot_id for known in state.boots):
        raise ValueError(f"boot {boot.boot_id} already ended")
    opened = open_restart_for_boot(
        restart_id=f"boot-{boot.boot_id}",
        host=state.host,
        boot_id=boot.boot_id,
        booted_at=boot.booted_at,
        ended_boot_id=state.boot.boot_id,
        at=boot.seen_at,
        previous=state.record,
    )
    state = replace(state, boots=(*state.boots, boot), scan_position={})
    if opened["outcome"] != "created":
        return replace(state, record=opened["record"])
    replaced = opened["superseded"] or state.record
    return _with_new_record(state, opened["record"], replaced)


def trimmed(state: RebootState) -> RebootState:
    """Return *state* without old history that nothing refers to.

    What is still owed is never dropped: unhandled boots, carried agents, and
    the records of summaries that have not arrived.
    """
    old_boots = [b.boot_id for b in state.boots[:-1] if b.handled_at is not None]
    dropped_boots = set(old_boots[: max(0, len(state.boots) - _KEEP_BOOTS)])
    owed = set(state.pending_notices)
    recent = state.earlier[-_KEEP_EARLIER_RECORDS:]
    state = replace(
        state,
        boots=tuple(b for b in state.boots if b.boot_id not in dropped_boots),
        earlier=tuple(
            record
            for record in state.earlier
            if record in recent or record["restart_id"] in owed
        ),
    )
    records = state.all_records()
    restart_ids = {record["restart_id"] for record in records}
    keys = {*state.carried, *(key for record in records for key in record["agents"])}
    return replace(
        state,
        turns={key: turn for key, turn in state.turns.items() if key in keys},
        notices={key: n for key, n in state.notices.items() if key in restart_ids},
    )


def _with_new_record(
    state: RebootState, record: dict[str, Any], replaced: dict[str, Any] | None
) -> RebootState:
    """Put *record* in the place of *replaced* and keep what that one owes."""
    if replaced is None:
        return replace(state, record=record)
    restart_id = replaced["restart_id"]
    owed = {
        key: CarriedAgent(restart_id, replaced["agents"][key])
        for key in outstanding_agents(replaced)
    }
    return replace(
        state,
        record=record,
        earlier=(*state.earlier, replaced),
        # An agent that is still carried got no decision from *replaced*, so
        # what the restart before that said about it stands.
        carried={**owed, **state.carried},
    )


def _undecided(record: Mapping[str, Any]) -> set[str]:
    """The agents that the record lists without an answer from after the boot."""
    agents = record["agents"].items()
    return {key for key, agent in agents if agent.get("after") is None}


def _names(events: Iterable[Mapping[str, Any]], name: str) -> bool:
    return any(event.get("event") == name for event in events)


def _time(at: float | None) -> float:
    return time.time() if at is None else float(at)


__all__ = ["RebootChange", "enter_boot", "trimmed"]
