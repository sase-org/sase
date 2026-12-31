"""The agent session whose view of its bead is being tracked.

That is the bead assigned to it, or else one it follows.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    globalize_owned_agent_name,
    normalize_owned_agent_name,
)
from sase.core.bead_changes_facade import (
    BeadChange,
    BeadChanges,
    BeadSessionRecord,
    BeadSessionRole,
    query_bead_changes,
    read_session_record,
    update_session_record,
)
from sase.env_contracts import SASE_AGENT_TURN_SESSION_ENV

_logger = logging.getLogger(__name__)

#: The owner of a bead must also read what other agents write on it. A follower
#: only reads what people change, so that the members of a swarm neither wake
#: each other nor see each other's findings.
OTHER_AGENTS_MUST_READ = True


@dataclass(frozen=True)
class BeadChangeSession:
    """One durable agent session and the bead it tracks.

    Every turn of a session shares ``session_id``, so a later turn continues
    from what an earlier one has seen.
    """

    session_id: str
    bead_id: str
    member_names: tuple[str, ...]
    """Names this session is known to write under."""

    identity: AgentIdentitySnapshot

    role: BeadSessionRole = "owner"
    """What the session is to the bead now. Its record can be behind this."""

    @property
    def is_owner(self) -> bool:
        return self.role == "owner"

    def must_read(self, change: BeadChange) -> bool:
        """Return whether this session has to read a published *change*."""
        return role_must_read(self.role, change)

    def record(self) -> BeadSessionRecord | None:
        """Return what this session has seen, or ``None`` when it has no record."""
        return read_session_record(self.session_id, self.bead_id)

    def update(self, *, at: str | None = None, **steps: object) -> None:
        """Merge one step into this session's record."""
        update_session_record(self.session_id, self.bead_id, at=at, **steps)

    def start(self, event_ids: Iterable[str]) -> None:
        """Record *event_ids* as what the bead held when this session started."""
        self.update(baseline_event_ids=list(event_ids), role=self.role)


@dataclass(frozen=True)
class LaunchBeadBaseline:
    """The events a bead already had before a launch read its text.

    Captured before prompt rendering and written only once the launch succeeds,
    stamped with :attr:`at` so the launch's starting point still wins over a
    first turn that started before the write ran.
    """

    bead_id: str
    event_ids: tuple[str, ...]
    at: str


def role_must_read(role: BeadSessionRole, change: BeadChange) -> bool:
    """Return whether an agent with *role* has to read a published *change*."""
    return change.by_person or (role == "owner" and OTHER_AGENTS_MUST_READ)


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
    from sase.assigned_bead import resolve_tracked_bead
    from sase.sase_agent import sase_agent_ref_for_turn

    try:
        identity = discover_agent_identity(env)
        if identity is None:
            return None
        tracked = resolve_tracked_bead(env=env, artifacts_dir=artifacts_dir)
        if tracked is None:
            return None
        snapshot = local_identity()
        agent = sase_agent_ref_for_turn(identity.name, snapshot)
    except Exception as exc:  # noqa: BLE001 - tracking never breaks its caller.
        _logger.warning("Could not identify the bead change session: %s", exc)
        return None
    return BeadChangeSession(
        session_id=agent.global_name,
        bead_id=tracked.bead_id,
        member_names=tuple(dict.fromkeys((identity.name, agent.local_name))),
        identity=snapshot,
        role=tracked.role,
    )


def change_session_id(agent_name: str) -> str:
    """Return the durable session ID behind one of this machine's agent names.

    *agent_name* may be a session or any of its turns.
    """
    from sase.sase_agent import sase_agent_ref_for_turn

    return sase_agent_ref_for_turn(agent_name, local_identity()).global_name


def change_session_name(session_id: str) -> str:
    """Return the name this machine shows for the agent behind *session_id*."""
    return normalize_owned_agent_name(session_id, local_identity())


@contextmanager
def agent_turn_session_env() -> Iterator[None]:
    """Tell the commands an agent runs inside this block which session it is.

    Wrap only the provider run. The runner and the finalizers start commands
    under the same agent name, and those must not use up the agent's reminder.
    """
    from sase.agent.identity import discover_agent_identity

    previous = os.environ.get(SASE_AGENT_TURN_SESSION_ENV)
    try:
        identity = discover_agent_identity()
        if identity is not None:
            os.environ[SASE_AGENT_TURN_SESSION_ENV] = change_session_id(identity.name)
    except Exception as exc:  # noqa: BLE001 - an agent without reminders still runs.
        _logger.warning("Could not identify the session for bead reminders: %s", exc)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(SASE_AGENT_TURN_SESSION_ENV, None)
        else:
            os.environ[SASE_AGENT_TURN_SESSION_ENV] = previous


def local_identity() -> AgentIdentitySnapshot:
    """Return enough identity to resolve this machine's own agent names.

    A full snapshot also scans every project for other owners, which takes
    seconds.
    """
    from sase.config import get_agent_owner_identity

    return AgentIdentitySnapshot(get_agent_owner_identity())


def session_bead_changes(
    session: BeadChangeSession,
    beads_dir: Path | str,
    seen: frozenset[str] = frozenset(),
    *,
    other_agents: bool | None = None,
) -> BeadChanges:
    """Return the changes *session* has to read, from one store snapshot.

    *other_agents* says whether other agents' changes count, which otherwise
    follows from the session's role. Raises ``ValueError`` when the store does not
    have the bead.
    """
    from sase.core.bead_touch_index_facade import (
        TouchQueryMember,
        touch_member_query_payload,
    )

    if other_agents is None:
        other_agents = session.is_owner and OTHER_AGENTS_MUST_READ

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
            other_agents=other_agents,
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
    """Return the must-read events *session* wrote itself, outside *seen*.

    A follower's count too, although it need not read any agent's changes: it
    may take the bead over later, and must not be told about its own then.
    """
    everything = query_bead_changes(
        beads_dir,
        session.bead_id,
        seen_ids=seen,
        other_agents=OTHER_AGENTS_MUST_READ,
    )
    if not any(change.origin == "agent" for change in everything.changes):
        return []
    unread = session_bead_changes(
        session, beads_dir, seen, other_agents=OTHER_AGENTS_MUST_READ
    )
    others = {change.event_id for change in unread.changes}
    return [
        change.event_id
        for change in everything.changes
        if change.event_id not in others
    ]


def read_launch_baseline(
    beads_dir: Path | str, bead_id: str
) -> LaunchBeadBaseline | None:
    """Snapshot *bead_id*'s event IDs and time before prompt text is read.

    Call this before reading the bead text that goes into a launch prompt: an
    edit in between then costs one extra read instead of being lost. Returns
    ``None`` on failure so the launch proceeds and each agent starts tracking
    on its first turn.
    """
    from sase.agent.identity import current_instant

    try:
        at = current_instant()
        snapshot = query_bead_changes(
            beads_dir, bead_id, other_agents=OTHER_AGENTS_MUST_READ
        )
        return LaunchBeadBaseline(
            bead_id=bead_id,
            event_ids=snapshot.event_ids,
            at=at,
        )
    except Exception as exc:  # noqa: BLE001 - tracking never fails a launch.
        _logger.warning(
            "Could not snapshot launch baseline for bead %s: %s", bead_id, exc
        )
        return None


def seed_launch_baselines(
    baseline: LaunchBeadBaseline | None,
    agents: Mapping[str, BeadSessionRole],
) -> None:
    """Write *baseline* as the starting point of each launched agent.

    *agents* gives the role of each one by name.

    Uses :attr:`LaunchBeadBaseline.at` so the earliest stamp wins if an agent
    already started its first turn. Clears a finishing cutoff left by an
    earlier run under the same name, while leaving any newer cutoff intact.
    Failures are logged so the agent falls back to starting on its first turn.
    """
    if baseline is None:
        return
    event_ids = list(baseline.event_ids)
    for agent_name, role in agents.items():
        try:
            session_id = change_session_id(agent_name)
            existing = read_session_record(session_id, baseline.bead_id)
            update_session_record(
                session_id,
                baseline.bead_id,
                at=baseline.at,
                baseline_event_ids=event_ids,
                role=role,
                clear_cutoff=existing is not None and existing.has_cutoff,
            )
        except Exception as exc:  # noqa: BLE001 - tracking never fails a launch.
            _logger.warning(
                "Could not record launch baseline for %s on bead %s: %s",
                agent_name,
                baseline.bead_id,
                exc,
            )


def start_change_session(
    *, artifacts_dir: Path | str | None, workspace_dir: Path | str
) -> None:
    """Record where the current session starts reading its bead.

    Runs before each prompt. A starting point already recorded — at launch or
    on an earlier turn — stands for the whole session, so changes that land
    before this turn stay unread.
    """
    session = current_change_session(artifacts_dir=artifacts_dir)
    if session is None:
        return
    try:
        record = session.record()
        if record is not None and record.baseline is not None:
            steps: dict[str, Any] = {}
            if record.has_cutoff:
                # The session is working again, so nothing is too late yet.
                steps["clear_cutoff"] = True
            if session.role != record.role and session.is_owner:
                steps["role"] = session.role
            if steps:
                session.update(**steps)
            return
        beads_dir = owning_beads_dir(session.bead_id, Path(workspace_dir))
        snapshot = session_bead_changes(session, beads_dir)
        session.start(snapshot.event_ids)
    except Exception as exc:  # noqa: BLE001 - an untracked agent still runs.
        _logger.warning(
            "Could not start tracking changes on bead %s: %s", session.bead_id, exc
        )


def record_takeover(artifacts_dir: Path | str) -> None:
    """Count the run in *artifacts_dir* as the owner of a bead it followed.

    Call this when a run takes on a bead while it works. A run that did not
    follow the bead has nothing to correct.
    """
    session = run_change_session(artifacts_dir)
    if session is None or not session.is_owner:
        return
    try:
        record = session.record()
        if record is not None and record.role != session.role:
            session.update(role=session.role)
    except Exception as exc:  # noqa: BLE001 - its next turn corrects this too.
        _logger.warning(
            "Could not record the new owner of bead %s: %s", session.bead_id, exc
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
    "LaunchBeadBaseline",
    "agent_turn_session_env",
    "change_session_id",
    "change_session_name",
    "current_change_session",
    "local_identity",
    "own_event_ids",
    "owning_beads_dir",
    "read_launch_baseline",
    "record_takeover",
    "role_must_read",
    "run_change_session",
    "seed_launch_baselines",
    "session_bead_changes",
    "start_change_session",
]
