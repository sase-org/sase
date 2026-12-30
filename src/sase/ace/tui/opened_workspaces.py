"""Loader for per-agent ``sase repo open`` artifact markers."""

from __future__ import annotations

from collections.abc import Mapping
import time
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.ace.tui.models.agent import Agent
from sase.linked_repos import (
    OPENED_LINKED_FILENAME,
    OPENED_SIBLINGS_FILENAME,
    OpenedRepoKind,
    opened_repo_records,
)

if TYPE_CHECKING:
    from sase._observed_repo_markers import ObservedRepoRecord

MAX_KEPT_OPENED_WORKSPACES = 50
_MIN_REREAD_INTERVAL_S = 0.5


@dataclass(frozen=True)
class OpenedWorkspaceDisplayEvent:
    """An opened repository workspace paired with an optional session role.

    ``observed`` marks a checkout in another workspace: the agent may read it but
    owns none of its changes. ``workspace_num`` is known only for those.
    """

    name: str
    workspace_dir: str
    reason: str
    opened_at: str
    agent_label: str | None = None
    kind: OpenedRepoKind = "linked"
    observed: bool = False
    workspace_num: int | None = None
    memory_prompted: bool = False
    memory_target_project: str | None = None

    @property
    def observed_badge(self) -> str:
        """Short label naming an observed checkout's workspace, else empty.

        Clones of one repo share a basename in every workspace, so a shortened
        path alone cannot tell two of them apart.
        """
        if not self.observed:
            return ""
        num = self.workspace_num
        workspace = "primary" if num is None or num <= 1 else f"#{num}"
        return f"{workspace} read-only"


@dataclass
class _OpenedWorkspacesCacheEntry:
    events: tuple[OpenedWorkspaceDisplayEvent, ...]
    # Capped separately so observations can never displace an owned checkout.
    owned_events: tuple[OpenedWorkspaceDisplayEvent, ...]
    marker_mtime_ns: tuple[int, ...]
    last_read_monotonic: float


_opened_workspaces_cache: dict[str, _OpenedWorkspacesCacheEntry] = {}
_opened_workspaces_context_cache: dict[
    tuple[str, ...], _OpenedWorkspacesCacheEntry
] = {}


def _stat_mtime_ns(path: Path) -> int:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def _artifact_root(agent: Agent) -> Path | None:
    artifacts_dir = agent.get_artifacts_dir()
    if not artifacts_dir:
        return None
    return Path(artifacts_dir).expanduser().resolve(strict=False)


def _marker_mtimes(artifact_root: Path | None) -> tuple[int, int, int]:
    if artifact_root is None:
        return (0, 0, 0)

    from sase._observed_repo_markers import OBSERVED_REPOS_FILENAME

    return (
        _stat_mtime_ns(artifact_root / OPENED_LINKED_FILENAME),
        _stat_mtime_ns(artifact_root / OPENED_SIBLINGS_FILENAME),
        _stat_mtime_ns(artifact_root / OBSERVED_REPOS_FILENAME),
    )


def _event_from_record(
    record: Mapping[str, Any],
    *,
    agent_label: str | None,
) -> OpenedWorkspaceDisplayEvent | None:
    name = str(record.get("name", "")).strip()
    if not name:
        return None
    memory_prompted = record.get("memory_prompted") is True
    raw_target = record.get("memory_target_project")
    memory_target_project = (
        raw_target.strip()
        if memory_prompted and isinstance(raw_target, str) and raw_target.strip()
        else None
    )
    return OpenedWorkspaceDisplayEvent(
        name=name,
        workspace_dir=str(record.get("workspace_dir", "")),
        reason=str(record.get("reason", "")),
        opened_at=str(record.get("opened_at", "")),
        agent_label=agent_label,
        kind=record.get("kind", "linked"),  # type: ignore[arg-type]
        memory_prompted=memory_prompted,
        memory_target_project=memory_target_project,
    )


def _event_from_observed_record(
    record: ObservedRepoRecord,
    *,
    agent_label: str | None,
) -> OpenedWorkspaceDisplayEvent:
    return OpenedWorkspaceDisplayEvent(
        name=record.name,
        workspace_dir=record.workspace_dir,
        reason=record.reason,
        opened_at=record.opened_at,
        agent_label=agent_label,
        kind=record.kind,
        observed=True,
        workspace_num=record.workspace_num,
        memory_prompted=record.memory_prompted,
        memory_target_project=record.memory_target_project,
    )


def _events_for_artifact_root(
    artifact_root: Path,
    *,
    agent_label: str | None,
) -> list[OpenedWorkspaceDisplayEvent]:
    """Return every owned and observed open recorded under *artifact_root*."""
    from sase._observed_repo_markers import observed_repo_records

    events = [
        event
        for record in opened_repo_records(artifact_root).values()
        if (event := _event_from_record(record, agent_label=agent_label)) is not None
    ]
    events.extend(
        _event_from_observed_record(record, agent_label=agent_label)
        for record in observed_repo_records(artifact_root).values()
    )
    return events


def _cache_entry(
    events: list[OpenedWorkspaceDisplayEvent],
    *,
    marker_mtime_ns: tuple[int, ...],
    now: float,
) -> _OpenedWorkspacesCacheEntry:
    ordered = _sort_events(events)
    return _OpenedWorkspacesCacheEntry(
        events=ordered[:MAX_KEPT_OPENED_WORKSPACES],
        owned_events=tuple(event for event in ordered if not event.observed)[
            :MAX_KEPT_OPENED_WORKSPACES
        ],
        marker_mtime_ns=marker_mtime_ns,
        last_read_monotonic=now,
    )


def _select_events(
    entry: _OpenedWorkspacesCacheEntry,
    *,
    limit: int,
    include_observed: bool,
) -> tuple[OpenedWorkspaceDisplayEvent, ...]:
    return (entry.events if include_observed else entry.owned_events)[:limit]


def _sort_events(
    events: list[OpenedWorkspaceDisplayEvent],
) -> tuple[OpenedWorkspaceDisplayEvent, ...]:
    return tuple(
        sorted(
            events,
            key=lambda event: (event.opened_at, event.agent_label or "", event.name),
            reverse=True,
        )
    )


def _load_opened_workspaces_for_agent(
    agent: Agent,
    *,
    limit: int = MAX_KEPT_OPENED_WORKSPACES,
    include_observed: bool = True,
) -> tuple[OpenedWorkspaceDisplayEvent, ...]:
    """Return repository workspaces opened by ``agent``, newest first.

    Uses an mtime-keyed cache + throttle so repeated detail-panel renders do
    not re-read marker JSON while the user is navigating.
    """

    artifact_root = _artifact_root(agent)
    if artifact_root is None:
        return ()

    now = time.monotonic()
    key = str(artifact_root)
    cached = _opened_workspaces_cache.get(key)
    current_mtime = _marker_mtimes(artifact_root)

    if cached is not None:
        recent = (now - cached.last_read_monotonic) < _MIN_REREAD_INTERVAL_S
        if recent or current_mtime == cached.marker_mtime_ns:
            return _select_events(
                cached, limit=limit, include_observed=include_observed
            )

    entry = _cache_entry(
        _events_for_artifact_root(artifact_root, agent_label=None),
        marker_mtime_ns=current_mtime,
        now=now,
    )
    _opened_workspaces_cache[key] = entry
    return _select_events(entry, limit=limit, include_observed=include_observed)


def load_opened_workspaces_for_agent_context(
    agent: Agent,
    *,
    limit: int = MAX_KEPT_OPENED_WORKSPACES,
    include_observed: bool = True,
) -> tuple[OpenedWorkspaceDisplayEvent, ...]:
    """Return opened linked-workspace events for an agent-session context.

    ``include_observed=False`` keeps only checkouts the agent owns, and applies
    *limit* after dropping the rest.
    """

    from sase.ace.tui.agent_context_members import (
        build_context_members,
        context_cache_key,
    )

    members = build_context_members(agent)
    if len(members) <= 1:
        return _load_opened_workspaces_for_agent(
            agent, limit=limit, include_observed=include_observed
        )

    now = time.monotonic()
    key = context_cache_key(members)
    cached = _opened_workspaces_context_cache.get(key)
    current_mtime = tuple(
        mtime
        for member in members
        for mtime in _marker_mtimes(
            Path(member.artifacts_dir).expanduser().resolve(strict=False)
            if member.artifacts_dir
            else None
        )
    )

    if cached is not None:
        recent = (now - cached.last_read_monotonic) < _MIN_REREAD_INTERVAL_S
        if recent or current_mtime == cached.marker_mtime_ns:
            return _select_events(
                cached, limit=limit, include_observed=include_observed
            )

    events: list[OpenedWorkspaceDisplayEvent] = []
    seen: set[tuple[str, str, str]] = set()
    for member in members:
        if not member.artifacts_dir:
            continue
        artifact_root = Path(member.artifacts_dir).expanduser().resolve(strict=False)
        for event in _events_for_artifact_root(artifact_root, agent_label=member.label):
            # One member can open the same repo in several workspaces.
            dedupe_key = (member.cache_key, event.name, event.workspace_dir)
            if dedupe_key in seen:
                continue
            seen.add(dedupe_key)
            events.append(event)

    entry = _cache_entry(events, marker_mtime_ns=current_mtime, now=now)
    _opened_workspaces_context_cache[key] = entry
    return _select_events(entry, limit=limit, include_observed=include_observed)
