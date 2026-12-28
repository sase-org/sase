"""What this machine remembers about its boots and the restart it recovers from.

These are the values and their saved form. The restart records in them belong to
the core: only :mod:`sase.core.machine_restart_facade` says what one means, or
changes it. The rest is this host's own bookkeeping, which the core never sees.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from types import UnionType
from typing import Any, get_args, get_origin, get_type_hints

from sase.core.machine_restart_facade import outstanding_agents, restart_is_active
from sase.core.process_identity import identity_boot_id

_SCHEMA_VERSION = 1

_Json = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Boot:
    """One run of the kernel that the service host saw."""

    boot_id: str
    booted_at: float
    seen_at: float
    handled_at: float | None = None
    """When every turn that its end cut off was accounted for."""


@dataclass(frozen=True, slots=True)
class Turn:
    """One exact turn. Its directory is its key in a restart record."""

    turn_dir: str
    """The canonical artifacts directory of the turn that was running."""
    artifacts_dir: str
    """The turn that the runner was launched for, which can be an earlier one."""
    project_file: str = ""
    pid: int | None = None
    process_identity: str = ""
    """The token of the process that was cut off, not of one that replaced it."""
    bead_id: str | None = None
    epic_id: str | None = None
    claim: str | None = None
    """The workspace claim that the restart found, as its row in the project file.

    It is empty if the turn had none. If the claim has changed since then,
    somebody else decides about the workspace, and the agent does not start.
    """

    @property
    def boot_id(self) -> str | None:
        """The boot that the process belonged to."""
        return identity_boot_id(self.process_identity)


@dataclass(frozen=True, slots=True)
class CarriedAgent:
    """An agent that an earlier restart still owes a return or an answer.

    *agent* is its row in that restart's record. If the row says ``starting``,
    find out what became of its ``launch_id`` before deciding about the agent
    again. If it was held or listed for the user, only a person continues it.
    """

    restart_id: str
    agent: _Json


@dataclass(frozen=True, slots=True)
class Notice:
    """The one summary that the user gets about a restart."""

    queued_at: float
    delivered_at: float | None = None
    attempts: int = 0
    error: str | None = None
    """Why the newest attempt failed."""


@dataclass(frozen=True, slots=True)
class RebootState:
    """Everything that is saved, as of one moment."""

    host: str
    boots: tuple[Boot, ...]
    """Oldest first. The last one is running, as far as the store knows."""
    record: _Json | None = None
    """The newest restart record, also once it is settled."""
    earlier: tuple[_Json, ...] = ()
    """The records before it, oldest first."""
    scan_position: _Json = field(default_factory=dict)
    """How far the search for cut-off turns got, in the search's own terms."""
    turns: dict[str, Turn] = field(default_factory=dict)
    """The turn behind each agent in any of the records."""
    carried: dict[str, CarriedAgent] = field(default_factory=dict)
    """Agents of earlier restarts that this one has not decided about."""
    notices: dict[str, Notice] = field(default_factory=dict)
    """By restart ID."""

    @property
    def boot(self) -> Boot:
        """The newest boot."""
        return self.boots[-1]

    @property
    def unhandled_boot_ids(self) -> tuple[str, ...]:
        """The ended boots that may have cut off turns nobody looked at yet.

        While there are any, an agent that is missing from the record is
        unknown. It is not known to be safe.
        """
        return tuple(b.boot_id for b in self.boots[:-1] if b.handled_at is None)

    @property
    def ended_boot_ids(self) -> tuple[str, ...]:
        """The boots to recover from, for ``judge_after_restart``.

        These are the unhandled boots, and those of the agents that are still
        owed a return, which may be asked about again right before a launch. If
        a boot is only here for such agents, no other turn of it may come back.
        """
        owed = [*self.carried]
        if self.record is not None:
            owed += outstanding_agents(self.record)
        boot_ids = dict.fromkeys(
            (*self.unhandled_boot_ids, *(self.turns[key].boot_id for key in owed))
        )
        return tuple(b for b in boot_ids if b and b != self.boot.boot_id)

    def agent_row(self, key: str) -> _Json:
        """Return what the newest restart that decided about an agent says.

        This is empty if no restart knows the agent.
        """
        row = None if self.record is None else self.record["agents"].get(key)
        carried = self.carried.get(key)
        # A new transfer owns the pre-pin claim even before its first verdict.
        if carried is not None and (row is None or row["state"] == "listed"):
            return carried.agent
        return row or {}

    @property
    def has_active_restart(self) -> bool:
        """Whether the newest restart is still under way."""
        return self.record is not None and restart_is_active(self.record)

    @property
    def pending_notices(self) -> tuple[str, ...]:
        """The restarts whose summary the user has not got, oldest first."""
        waiting = [
            (notice.queued_at, restart_id)
            for restart_id, notice in self.notices.items()
            if notice.delivered_at is None
        ]
        return tuple(restart_id for _, restart_id in sorted(waiting))

    def record_of(self, restart_id: str) -> _Json | None:
        """Return the saved record of a restart."""
        for record in self.all_records():
            if record["restart_id"] == restart_id:
                return record
        return None

    def all_records(self) -> tuple[_Json, ...]:
        """Return every saved record, oldest first."""
        return self.earlier if self.record is None else (*self.earlier, self.record)


def encode_state(state: RebootState) -> _Json:
    """Return the JSON form of *state*."""
    return {"schema_version": _SCHEMA_VERSION, **asdict(state)}


def decode_state(saved: object) -> RebootState:
    """Return the state that *saved* describes.

    Raises ``ValueError`` for anything that this version would not have saved.
    Half-understood state could bring back an agent that must stay down.
    """
    if not isinstance(saved, dict):
        raise ValueError("it is not an object")
    fields = dict(saved)
    version = fields.pop("schema_version", None)
    if version != _SCHEMA_VERSION:
        raise ValueError(f"schema_version is {version!r}, not {_SCHEMA_VERSION}")
    fields["boots"] = _tuple(fields.get("boots"), lambda row: build_checked(Boot, row))
    fields["earlier"] = _tuple(fields.get("earlier"), lambda row: row)
    for name, cls in (("turns", Turn), ("carried", CarriedAgent), ("notices", Notice)):
        fields[name] = _rows(fields.get(name), cls)
    state = build_checked(RebootState, fields)
    _check(state)
    return state


def _check(state: RebootState) -> None:
    """Refuse a state whose parts do not fit together."""
    boot_ids = [boot.boot_id for boot in state.boots]
    if not state.host or not boot_ids or not all(boot_ids):
        raise ValueError("it names no host or no boot")
    if len(set(boot_ids)) != len(boot_ids) or state.boot.handled_at is not None:
        raise ValueError("its list of boots is inconsistent")
    agents = set(state.carried)
    for record in state.all_records():
        if not isinstance(record, dict):
            raise ValueError("a restart record is not an object")
        restart_is_active(record)  # Parses the whole record, or raises.
        if "agents" not in record:
            raise ValueError("a restart record has no agents")
        agents.update(record["agents"])
    if unknown := sorted(agents - state.turns.keys()):
        raise ValueError(f"no turn is saved for {', '.join(unknown)}")
    for key, turn in state.turns.items():
        if key != turn.turn_dir or not Path(key).is_absolute():
            raise ValueError(f"{key!r} is not the directory of its turn")


def build_checked[T](cls: type[T], saved: object) -> T:
    """Return the *cls* that *saved* describes, or raise ``ValueError``."""
    if not isinstance(saved, dict):
        raise ValueError(f"{cls.__name__} is not an object")
    try:
        value = cls(**saved)
    except TypeError as error:
        raise ValueError(str(error)) from error
    for name, hint in get_type_hints(cls).items():
        kinds = get_args(hint) if isinstance(hint, UnionType) else (hint,)
        # A generic such as ``dict[str, Any]`` can only be checked as ``dict``.
        plain = tuple(get_origin(kind) or kind for kind in kinds)
        if not isinstance(getattr(value, name), plain):
            raise ValueError(f"{cls.__name__}.{name} has the wrong type")
    return value


def _rows[T](saved: object, cls: type[T]) -> dict[str, T]:
    if not isinstance(saved, dict):
        raise ValueError(f"the {cls.__name__} rows are not an object")
    return {key: build_checked(cls, row) for key, row in saved.items()}


def _tuple[T](saved: object, build: Callable[[Any], T]) -> tuple[T, ...]:
    if not isinstance(saved, list):
        raise ValueError("a list is missing")
    return tuple(build(row) for row in saved)


__all__ = [
    "Boot",
    "CarriedAgent",
    "Notice",
    "RebootState",
    "Turn",
    "build_checked",
    "decode_state",
    "encode_state",
]
