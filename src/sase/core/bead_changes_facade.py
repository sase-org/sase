"""Python facade for unread bead changes and the bead change ledger.

``sase-core`` decides which bead events an agent must read (``bead/changes``)
and owns the two kinds of ledger file under ``~/.sase/bead_changes/``
(``bead/change_ledger``): a *signal* per bead with its latest must-read events,
and a *session record* per agent session and bead with what that session has
seen. Its module docs give the file layout and the rule for comparing the two.

Everything here raises on failure. The callers in ``sase.bead.changes`` log and
carry on, so tracking never breaks the command it watches.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sase.core.paths import sase_subdir

_LEDGER_DIRNAME = "bead_changes"

BeadSessionRole = Literal["owner", "follower"]


@dataclass(frozen=True)
class BeadChange:
    """One must-read bead event. Never holds note or field text."""

    event_id: str
    kind: str
    origin: str
    actor: str
    timestamp: str
    fields: tuple[str, ...] = ()

    @property
    def by_person(self) -> bool:
        """Whether a person made the change, here or through an integration."""
        return self.origin in {"human", "bridge"}

    @classmethod
    def from_wire(cls, payload: Mapping[str, Any]) -> BeadChange:
        """Build from a core change or a ledger signal event."""
        return cls(
            event_id=str(payload["event_id"]),
            kind=str(payload["kind"]),
            origin=str(payload["origin"]),
            # Core omits the actor when an old event names only the bead's
            # creator, but the ledger requires the key.
            actor=str(payload.get("actor") or ""),
            timestamp=str(payload["timestamp"]),
            fields=tuple(str(field) for field in payload.get("fields") or ()),
        )

    def to_wire(self) -> dict[str, Any]:
        """Return the ledger's signal-event shape, also used in JSON output."""
        return {
            "event_id": self.event_id,
            "kind": self.kind,
            "fields": list(self.fields),
            "origin": self.origin,
            "actor": self.actor,
            "timestamp": self.timestamp,
        }


@dataclass(frozen=True)
class BeadChanges:
    """The changes on one bead, from a single read of its events."""

    event_ids: tuple[str, ...]
    """Every event on the bead in this snapshot, must-read or not."""

    changes: tuple[BeadChange, ...]


@dataclass(frozen=True)
class BeadSessionRecord:
    """What one agent session has seen of one bead."""

    session_id: str

    baseline: frozenset[str] | None
    """Events that existed when the session started; ``None`` until seeded."""

    read_at: Mapping[str, str]
    """When the session first read each event it had not seen before."""

    written: frozenset[str]
    shown: frozenset[str]
    """Events a reminder already listed in full. Being shown is not being read."""

    cutoff: frozenset[str] | None
    """Events still unread when finishing started; ``None`` while working."""

    role: BeadSessionRole = "owner"
    """Records from before follower tracking belong to owners."""

    @property
    def has_cutoff(self) -> bool:
        return self.cutoff is not None

    @property
    def read(self) -> frozenset[str]:
        return frozenset(self.read_at)

    @property
    def seen(self) -> frozenset[str]:
        """Events this session never has to read again."""
        return (self.baseline or frozenset()) | self.read | self.written


def query_bead_changes(
    beads_dir: Path | str,
    bead_id: str,
    *,
    other_agents: bool,
    seen_ids: Iterable[str] = (),
    session_members: Mapping[str, Any] | None = None,
) -> BeadChanges:
    """Return the must-read changes on *bead_id* outside *seen_ids*.

    *session_members* is a :func:`touch_member_query_payload` dict naming the
    asking session, whose own events never count. *other_agents* says whether
    another agent's changes do. Raises ``ValueError`` when the store does not
    have the bead.
    """
    binding = _binding("bead_unread_changes")
    payload = binding(
        str(beads_dir),
        bead_id,
        sorted(seen_ids),
        dict(session_members or {}),
        other_agents,
    )
    return BeadChanges(
        event_ids=tuple(str(event_id) for event_id in payload["event_ids"]),
        changes=tuple(BeadChange.from_wire(change) for change in payload["changes"]),
    )


def publish_change_signal(bead_id: str, changes: Sequence[BeadChange]) -> None:
    """Merge *changes* into the bead's signal."""
    binding = _binding("bead_change_signal_publish")
    binding(_ledger_root(), bead_id, [change.to_wire() for change in changes])


def read_change_signal(bead_id: str) -> tuple[BeadChange, ...]:
    """Return the bead's signalled changes, oldest first."""
    payload = _binding("bead_change_signal_read")(_ledger_root(), bead_id)
    if payload is None:
        return ()
    return tuple(BeadChange.from_wire(event) for event in payload["events"])


def read_session_record(session_id: str, bead_id: str) -> BeadSessionRecord | None:
    """Return one session's record, or ``None`` when missing or damaged."""
    binding = _binding("bead_change_session_read")
    payload = binding(_ledger_root(), session_id, bead_id)
    return None if payload is None else _record_from_wire(payload)


def list_session_records(bead_id: str) -> tuple[BeadSessionRecord, ...]:
    """Return every session's record of one bead."""
    binding = _binding("bead_change_session_list")
    return tuple(_record_from_wire(item) for item in binding(_ledger_root(), bead_id))


def update_session_record(
    session_id: str,
    bead_id: str,
    *,
    at: str | None = None,
    **steps: Any,
) -> None:
    """Merge one ``BeadSessionRecordUpdateWire`` step into a session's record.

    *at* is an RFC 3339 instant with an offset; omitted, the current UTC time is
    used. Pass ``role="owner"`` or ``role="follower"`` to record a role. Omit it
    for ordinary updates such as reads.
    """
    from sase.agent.identity import current_instant

    binding = _binding("bead_change_session_update")
    binding(
        _ledger_root(),
        {
            "session_id": session_id,
            "bead_id": bead_id,
            "at": current_instant() if at is None else at,
            **steps,
        },
    )


def tracked_bead_ids() -> tuple[str, ...]:
    """Return the beads at least one session has a record for."""
    binding = _binding("bead_change_ledger_tracked_beads")
    return tuple(str(bead_id) for bead_id in binding(_ledger_root()))


def _binding(name: str) -> Any:
    from sase.core.rust import require_rust_binding

    return require_rust_binding(name)


def _ledger_root() -> str:
    return str(sase_subdir(_LEDGER_DIRNAME))


def _record_from_wire(payload: Mapping[str, Any]) -> BeadSessionRecord:
    baseline = payload.get("baseline")
    cutoff = payload.get("cutoff")
    return BeadSessionRecord(
        session_id=str(payload["session_id"]),
        baseline=None if baseline is None else frozenset(baseline["event_ids"]),
        read_at=dict(payload["read"]),
        written=frozenset(payload["written"]),
        shown=frozenset(payload["shown"]),
        cutoff=None if cutoff is None else frozenset(cutoff["event_ids"]),
        role=payload.get("role", "owner"),
    )


__all__ = [
    "BeadChange",
    "BeadChanges",
    "BeadSessionRecord",
    "BeadSessionRole",
    "list_session_records",
    "publish_change_signal",
    "query_bead_changes",
    "read_change_signal",
    "read_session_record",
    "tracked_bead_ids",
    "update_session_record",
]
