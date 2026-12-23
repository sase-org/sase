"""The agent session whose view of its assigned bead is being tracked."""

from __future__ import annotations

import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    globalize_owned_agent_name,
)
from sase.core.bead_changes_facade import (
    BeadChanges,
    BeadSessionRecord,
    query_bead_changes,
    read_session_record,
    update_session_record,
)

_logger = logging.getLogger(__name__)

#: An agent must also read what other agents write on its bead.
OTHER_AGENTS_MUST_READ = True


@dataclass(frozen=True)
class BeadChangeSession:
    """One durable agent session and the bead assigned to it.

    Every turn of a session shares ``session_id``, so a later turn continues
    from what an earlier one has seen.
    """

    session_id: str
    bead_id: str
    member_names: tuple[str, ...]
    """Names this session is known to write under."""

    identity: AgentIdentitySnapshot

    def record(self) -> BeadSessionRecord | None:
        """Return what this session has seen, or ``None`` when it has no record."""
        return read_session_record(self.session_id, self.bead_id)

    def update(self, **steps: object) -> None:
        """Merge one step into this session's record."""
        update_session_record(self.session_id, self.bead_id, **steps)


def current_change_session(
    *, artifacts_dir: Path | str | None = None
) -> BeadChangeSession | None:
    """Return the session this process belongs to, if an agent has a bead.

    A person, a monitored command and a job have no agent identity, so they
    have no session.
    """
    return _change_session(os.environ, artifacts_dir)


def run_change_session(artifacts_dir: Path | str) -> BeadChangeSession | None:
    """Return the session of the run that owns *artifacts_dir*.

    Reads only that run's metadata. The process settling a monitor may belong
    to another agent, whose environment names another session and bead.
    """
    return _change_session({"SASE_ARTIFACTS_DIR": str(artifacts_dir)}, artifacts_dir)


def _change_session(
    env: Mapping[str, str], artifacts_dir: Path | str | None
) -> BeadChangeSession | None:
    from sase.agent.identity import discover_agent_identity
    from sase.bead.assigned_bead import resolve_assigned_bead_id

    try:
        identity = discover_agent_identity(env)
        if identity is None:
            return None
        bead_id = resolve_assigned_bead_id(env=env, artifacts_dir=artifacts_dir)
        if bead_id is None:
            return None
        from sase.config import get_agent_owner_identity
        from sase.sase_agent import sase_agent_ref_for_turn

        # The owner alone resolves this machine's own names. A full snapshot
        # also scans every project for other owners, which takes seconds.
        snapshot = AgentIdentitySnapshot(get_agent_owner_identity())
        agent = sase_agent_ref_for_turn(identity.name, snapshot)
    except Exception as exc:  # noqa: BLE001 - tracking never breaks its caller.
        _logger.warning("Could not identify the bead change session: %s", exc)
        return None
    return BeadChangeSession(
        session_id=agent.global_name,
        bead_id=bead_id,
        member_names=tuple(dict.fromkeys((identity.name, agent.local_name))),
        identity=snapshot,
    )


def session_bead_changes(
    session: BeadChangeSession,
    beads_dir: Path | str,
    seen: frozenset[str] = frozenset(),
) -> BeadChanges:
    """Return the changes *session* has to read, from one store snapshot.

    Raises ``ValueError`` when the store does not have the bead.
    """
    from sase.core.bead_touch_index_facade import (
        TouchQueryMember,
        touch_member_query_payload,
    )

    def query(names: tuple[str, ...]) -> BeadChanges:
        return query_bead_changes(
            beads_dir,
            session.bead_id,
            seen_ids=seen,
            session_members=touch_member_query_payload(
                [
                    TouchQueryMember(
                        globalize_owned_agent_name(name, session.identity), name
                    )
                    for name in names
                ],
                session.identity,
            ),
            other_agents=OTHER_AGENTS_MUST_READ,
        )

    found = query(session.member_names)
    # Core matches exact names, and a session gains turns over its life. Ask
    # again only when an unread change was written by another of its turns.
    other_turns = tuple(
        dict.fromkeys(
            change.actor
            for change in found.changes
            if change.origin == "agent" and _is_session_turn(change.actor, session)
        )
    )
    return query((*session.member_names, *other_turns)) if other_turns else found


def own_event_ids(
    session: BeadChangeSession, beads_dir: Path | str, seen: frozenset[str]
) -> list[str]:
    """Return the must-read events *session* wrote itself, outside *seen*."""
    everything = query_bead_changes(
        beads_dir,
        session.bead_id,
        seen_ids=seen,
        other_agents=OTHER_AGENTS_MUST_READ,
    )
    if not any(change.origin == "agent" for change in everything.changes):
        return []
    unread = session_bead_changes(session, beads_dir, seen)
    others = {change.event_id for change in unread.changes}
    return [
        change.event_id
        for change in everything.changes
        if change.event_id not in others
    ]


def start_change_session(
    *, artifacts_dir: Path | str | None, workspace_dir: Path | str
) -> None:
    """Record where the current session starts reading its bead.

    Runs before each prompt. The first turn's starting point stands for the
    whole session, so a change that lands between two turns stays unread.
    """
    session = current_change_session(artifacts_dir=artifacts_dir)
    if session is None:
        return
    try:
        record = session.record()
        if record is not None and record.baseline is not None:
            if record.has_cutoff:
                # The session is working again, so nothing is too late yet.
                session.update(clear_cutoff=True)
            return
        beads_dir = owning_beads_dir(session.bead_id, Path(workspace_dir))
        snapshot = session_bead_changes(session, beads_dir)
        session.update(baseline_event_ids=list(snapshot.event_ids))
    except Exception as exc:  # noqa: BLE001 - an untracked agent still runs.
        _logger.warning(
            "Could not start tracking changes on bead %s: %s", session.bead_id, exc
        )


def owning_beads_dir(bead_id: str, cwd: Path | None = None) -> Path:
    """Return the store that owns *bead_id*, preferring the local one."""
    from sase.bead.operation_context import resolve_operation_context_for_targets

    return resolve_operation_context_for_targets([bead_id], cwd=cwd).beads_dir


def _is_session_turn(actor: str, session: BeadChangeSession) -> bool:
    from sase.sase_agent import sase_agent_ref_for_turn

    try:
        agent = sase_agent_ref_for_turn(actor, session.identity)
        return agent.global_name == session.session_id
    except Exception:  # noqa: BLE001 - an unusable name belongs to nobody.
        return False


__all__ = [
    "OTHER_AGENTS_MUST_READ",
    "BeadChangeSession",
    "current_change_session",
    "own_event_ids",
    "owning_beads_dir",
    "run_change_session",
    "session_bead_changes",
    "start_change_session",
]
