"""WAITING ON / WAITED ON BY jump-roster rendering for agent prompt panels."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import datetime
from typing import TYPE_CHECKING

from rich.text import Text

from sase.agent.status_buckets import agent_status_bucket

from ...models.agent import Agent, AgentType
from ...models.agent_hoods import AgentIdentity
from ...models.agent_owner_badge import agent_owner_badge_label
from ...models.agent_wait_targets import WaitTargetView, agent_wait_target_views
from ...models.fold_scale import FoldScale
from ...models.fold_state import FoldLevel
from ._agent_display_content import get_phase_label
from ._member_roster import (
    MemberJumpMap,
    MemberJumpNumbering,
    MemberRosterEntry,
    append_member_roster,
)
from ._member_roster_digest import agent_roster_digest, agent_roster_duration

if TYPE_CHECKING:
    from sase.ace.tui._agent_completion_wait_models import (
        AgentWaitStatusMaps,
        WaitTargetOwner,
    )

WAITING_ON_SECTION_ID = "waiting_on"
WAITING_ON_IDENTITY_COLOR = "#AF87FF"
WAITING_ON_ROSTER_TITLE = "WAITING ON"
WAITING_ON_ANCHOR_PREFIX = "wait:"

WAITED_ON_BY_SECTION_ID = "waited_on_by"
WAITED_ON_BY_IDENTITY_COLOR = "#FF87D7"
WAITED_ON_BY_ROSTER_TITLE = "WAITED ON BY"
WAITED_ON_BY_ANCHOR_PREFIX = "waited:"

_MISSING_IDENTITY: AgentIdentity = (AgentType.RUNNING, "?", None)


def wait_roster_entries(
    agent: Agent,
    maps: AgentWaitStatusMaps | None,
    *,
    unread_agent_ids: Collection[AgentIdentity] = (),
    marked_identities: Collection[AgentIdentity] = (),
    now: datetime | None = None,
) -> tuple[tuple[MemberRosterEntry, ...], tuple[MemberRosterEntry, ...]]:
    """Return WAITING ON then WAITED ON BY roster entries for *agent*."""
    waiting_on: tuple[MemberRosterEntry, ...] = ()
    if maps is not None and agent_status_bucket(agent) == "Waiting":
        waiting_on = tuple(
            _entry_for_wait_view(
                view,
                maps,
                unread_agent_ids=unread_agent_ids,
                marked_identities=marked_identities,
                now=now,
            )
            for view in agent_wait_target_views(agent, maps)
        )
    waited_on_by: tuple[MemberRosterEntry, ...] = ()
    if maps is not None:
        waiters = maps.waited_on_by.get(agent.identity, ())
        waited_on_by = tuple(
            _entry_for_waiter(
                owner,
                maps,
                unread_agent_ids=unread_agent_ids,
                marked_identities=marked_identities,
                now=now,
            )
            for owner in waiters
        )
    return waiting_on, waited_on_by


def numbered_wait_roster_count(entries: Sequence[MemberRosterEntry]) -> int:
    """Return how many wait-roster rows consume a shared jump number."""
    return sum(1 for entry in entries if entry.is_numbered)


def append_waiting_on_section(
    text: Text,
    *,
    agent: Agent,
    entries: Sequence[MemberRosterEntry],
    panel_level: FoldLevel,
    scale: FoldScale,
    section_fold_overrides: Mapping[str, FoldLevel] | None = None,
    numbering: MemberJumpNumbering | None = None,
) -> MemberJumpMap | None:
    """Append the WAITING ON roster and return its jump map."""
    return _append_wait_section(
        text,
        container_identity=agent.identity,
        entries=entries,
        title=WAITING_ON_ROSTER_TITLE,
        accent=WAITING_ON_IDENTITY_COLOR,
        section_id=WAITING_ON_SECTION_ID,
        member_anchor_prefix=WAITING_ON_ANCHOR_PREFIX,
        panel_level=panel_level,
        scale=scale,
        section_fold_overrides=section_fold_overrides,
        numbering=numbering,
        hidden_tail_label="wait targets",
    )


def append_waited_on_by_section(
    text: Text,
    *,
    agent: Agent,
    entries: Sequence[MemberRosterEntry],
    panel_level: FoldLevel,
    scale: FoldScale,
    section_fold_overrides: Mapping[str, FoldLevel] | None = None,
    numbering: MemberJumpNumbering | None = None,
) -> MemberJumpMap | None:
    """Append the WAITED ON BY roster and return its jump map."""
    return _append_wait_section(
        text,
        container_identity=agent.identity,
        entries=entries,
        title=WAITED_ON_BY_ROSTER_TITLE,
        accent=WAITED_ON_BY_IDENTITY_COLOR,
        section_id=WAITED_ON_BY_SECTION_ID,
        member_anchor_prefix=WAITED_ON_BY_ANCHOR_PREFIX,
        panel_level=panel_level,
        scale=scale,
        section_fold_overrides=section_fold_overrides,
        numbering=numbering,
        hidden_tail_label="waiters",
    )


def _append_wait_section(
    text: Text,
    *,
    container_identity: AgentIdentity,
    entries: Sequence[MemberRosterEntry],
    title: str,
    accent: str,
    section_id: str,
    member_anchor_prefix: str,
    panel_level: FoldLevel,
    scale: FoldScale,
    section_fold_overrides: Mapping[str, FoldLevel] | None,
    numbering: MemberJumpNumbering | None,
    hidden_tail_label: str,
) -> MemberJumpMap | None:
    if not entries:
        return None
    overrides = section_fold_overrides or {}
    if numbering is None:
        numbering = MemberJumpNumbering(total=numbered_wait_roster_count(entries))
    return append_member_roster(
        text,
        container_identity=container_identity,
        entries=entries,
        title=title,
        accent=accent,
        panel_level=panel_level,
        section_fold_overrides=overrides,
        fold_scale=scale,
        section_id=section_id,
        member_anchor_prefix=member_anchor_prefix,
        numbering=numbering,
        hidden_tail_label=hidden_tail_label,
        target_role="wait_target",
    )


def _entry_for_wait_view(
    view: WaitTargetView,
    maps: AgentWaitStatusMaps,
    *,
    unread_agent_ids: Collection[AgentIdentity],
    marked_identities: Collection[AgentIdentity],
    now: datetime | None,
) -> MemberRosterEntry:
    agent = _agent_for_identity(maps, view.identity)
    if agent is None:
        return MemberRosterEntry(
            identity=_MISSING_IDENTITY,
            presented_name=view.label,
            label=view.label,
            kind="agent",
            status="?",
            model="—",
            duration="—",
            is_numbered=False,
        )
    return _entry_for_agent(
        agent,
        label=view.label,
        unread_agent_ids=unread_agent_ids,
        marked_identities=marked_identities,
        now=now,
    )


def _entry_for_waiter(
    owner: WaitTargetOwner,
    maps: AgentWaitStatusMaps,
    *,
    unread_agent_ids: Collection[AgentIdentity],
    marked_identities: Collection[AgentIdentity],
    now: datetime | None,
) -> MemberRosterEntry:
    agent = _agent_for_identity(maps, owner.identity)
    label = owner.label or "unknown waiter"
    if agent is None:
        return MemberRosterEntry(
            identity=_MISSING_IDENTITY,
            presented_name=label,
            label=label,
            kind="agent",
            status="WAITING",
            effective_bucket="Waiting",
            model="—",
            duration="—",
            is_numbered=False,
        )
    return _entry_for_agent(
        agent,
        label=label,
        unread_agent_ids=unread_agent_ids,
        marked_identities=marked_identities,
        now=now,
    )


def _entry_for_agent(
    agent: Agent,
    *,
    label: str,
    unread_agent_ids: Collection[AgentIdentity],
    marked_identities: Collection[AgentIdentity],
    now: datetime | None,
) -> MemberRosterEntry:
    phase_label = get_phase_label(agent)
    kind = "agent" if phase_label == "AGENT" else phase_label
    is_dismissed = bool(getattr(agent, "_loaded_from_dismissed_bundle", False))
    return MemberRosterEntry(
        identity=agent.identity,
        presented_name=(
            agent.presented_identity_name
            or agent.presented_agent_name
            or agent.display_name
        ),
        label=label,
        kind=kind,
        status=agent.display_status,
        effective_bucket=agent_status_bucket(agent),
        model=agent.model or "default",
        duration=agent_roster_duration(agent, now=now),
        digest=agent_roster_digest(agent),
        is_dismissed=is_dismissed,
        is_marked=agent.identity in marked_identities,
        is_unread=agent.identity in unread_agent_ids,
        target_role="dismissed" if is_dismissed else "wait_target",
        owner_badge=agent_owner_badge_label(agent),
    )


def _agent_for_identity(
    maps: AgentWaitStatusMaps, identity: object | None
) -> Agent | None:
    if identity is None:
        return None
    agent = maps.agents_by_identity.get(identity)
    return agent if isinstance(agent, Agent) else None


__all__ = [
    "WAITED_ON_BY_IDENTITY_COLOR",
    "WAITED_ON_BY_ROSTER_TITLE",
    "WAITED_ON_BY_SECTION_ID",
    "WAITING_ON_IDENTITY_COLOR",
    "WAITING_ON_ROSTER_TITLE",
    "WAITING_ON_SECTION_ID",
    "append_waited_on_by_section",
    "append_waiting_on_section",
    "numbered_wait_roster_count",
    "wait_roster_entries",
]
