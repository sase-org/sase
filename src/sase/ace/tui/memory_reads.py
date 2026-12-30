"""Loader for per-agent ``sase memory read`` audit events."""

from __future__ import annotations

import fcntl
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from sase.ace.tui.models.agent import Agent
from sase.ace.tui.util.bounded_lru import BoundedLRUCache
from sase.agent.launch_project import launch_project_key_for_paths
from sase.main.init_memory.config import project_memory_name
from sase.memory.locks import locked_file
from sase.memory.read_log import (
    MemoryReadEvent,
    memory_read_event_targets,
    memory_read_log_path,
    memory_read_owner,
)

if TYPE_CHECKING:
    from sase.memory._read_log_query_facade import MemoryAuditSourceIdentity

MAX_KEPT_READS = 50
_MIN_REREAD_INTERVAL_S = 0.5
_MAX_DERIVED_CACHE_ENTRIES = 128
_SourceIdentity = tuple[int, int, int, int, bool]


@dataclass(frozen=True)
class MemoryReadDisplayEvent:
    """A memory-read event paired with an optional session role label.

    ``agent_label`` is ``None`` for ordinary (single-member) rows so the
    existing per-agent visual shape is preserved; session rows set it to the
    producing member's compact role label (e.g. ``plan``, ``coder``).
    """

    event: MemoryReadEvent
    agent_label: str | None = None
    owned_targets: tuple[tuple[str, str], ...] = field(init=False)

    def __post_init__(self) -> None:
        # Resolve ownership once when loading, outside the render loop.
        object.__setattr__(
            self,
            "owned_targets",
            tuple(
                (memory_read_owner(self.event, path), path)
                for path in memory_read_event_targets(self.event)
            ),
        )


@dataclass
class _MemoryReadsCacheEntry:
    events: tuple[MemoryReadEvent, ...]
    identity: _SourceIdentity
    last_read_monotonic: float


@dataclass
class _MemoryReadsContextCacheEntry:
    events: tuple[MemoryReadDisplayEvent, ...]
    identity: _SourceIdentity
    last_read_monotonic: float


_memory_reads_cache: BoundedLRUCache[tuple[str, str], _MemoryReadsCacheEntry] = (
    BoundedLRUCache(_MAX_DERIVED_CACHE_ENTRIES)
)
_memory_reads_context_cache: BoundedLRUCache[
    tuple[str, tuple[str, ...]], _MemoryReadsContextCacheEntry
] = BoundedLRUCache(_MAX_DERIVED_CACHE_ENTRIES)


def legacy_audit_project_name(workspace_dir: str | None) -> str | None:
    """Return the historical workspace-derived name shared with skill-use logs."""
    if workspace_dir:
        try:
            return project_memory_name(Path(workspace_dir))
        except Exception:
            pass
    try:
        return project_memory_name(Path.cwd())
    except Exception:
        return None


def memory_read_log_paths_for_agent(
    agent: Agent, legacy: str | None
) -> tuple[Path, ...]:
    """Watch the launch log and any distinct, existing pre-launch-key log.

    Looking up an absent legacy log under a lock would create a stray project
    directory. Only the worker calls this, never the render path.
    """
    project = launch_project_key_for_paths(
        Path(agent.artifacts_dir) if agent.artifacts_dir else None, agent.project_file
    )
    if not project:
        return (memory_read_log_path(legacy),) if legacy else ()
    primary = memory_read_log_path(project)
    if legacy and legacy != project:
        old = memory_read_log_path(legacy)
        if old != primary and old.is_file():
            return primary, old
    return (primary,)


def _merge_reads[T](
    batches: list[tuple[T, ...]], event_for: Callable[[T], MemoryReadEvent], limit: int
) -> tuple[T, ...]:
    """Prefer the launch copy of a repeated ID, then cap across logs."""
    if not batches:
        return ()
    if len(batches) == 1:
        return batches[0][:limit]
    unique: dict[str, T] = {}
    for batch in batches:
        for item in batch:
            unique.setdefault(event_for(item).id, item)
    newest = sorted(
        unique.values(), key=lambda item: event_for(item).timestamp, reverse=True
    )
    return tuple(newest[: min(limit, MAX_KEPT_READS)])


def _cache_key(project: str, agent: Agent) -> tuple[str, str]:
    from sase.ace.tui.llm_calls.cache import get_cache_key

    return (project, get_cache_key(agent))


def _log_source_identity(path: Path) -> _SourceIdentity:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return (0, 0, 0, 0, True)
    except OSError:
        return (0, 0, 0, 0, True)
    return (
        int(stat.st_dev),
        int(stat.st_ino),
        int(stat.st_mtime_ns),
        int(stat.st_size),
        False,
    )


def _audit_source_to_identity(
    source: MemoryAuditSourceIdentity,
) -> _SourceIdentity:
    return (
        int(source.dev),
        int(source.ino),
        int(source.mtime_ns),
        int(source.size),
        bool(source.missing),
    )


def _query_single_agent_rows(
    log_path: Path,
    *,
    artifacts_dir: str | None,
    agent_name: str | None,
) -> tuple[tuple[MemoryReadEvent, ...], _SourceIdentity] | None:
    from sase.memory._read_log_query_facade import query_memory_audit

    try:
        with locked_file(log_path.with_suffix(".lock"), fcntl.LOCK_SH):
            rows, source = query_memory_audit(
                log_path,
                members=[
                    {
                        "artifacts_dir": artifacts_dir,
                        "agent_name": agent_name,
                    }
                ],
                limit=MAX_KEPT_READS,
                deduplicate=False,
            )
    except Exception:
        return None
    events = tuple(row.event for row in rows)
    return events, _audit_source_to_identity(source)


def _load_memory_reads_for_agent(
    agent: Agent, *, limit: int = MAX_KEPT_READS
) -> tuple[MemoryReadEvent, ...]:
    """Return memory-read events attributed to ``agent``, newest first.

    Uses a bounded targeted Rust query plus an identity-keyed cache and
    throttle to make repeated calls cheap on the j/k navigation hot path.
    """
    legacy = legacy_audit_project_name(agent.workspace_dir)
    return _merge_reads(
        [
            _single_log_reads(agent, path)
            for path in memory_read_log_paths_for_agent(agent, legacy)
        ],
        lambda event: event,
        limit,
    )


def _single_log_reads(agent: Agent, log_path: Path) -> tuple[MemoryReadEvent, ...]:
    now = time.monotonic()
    key = _cache_key(log_path.parent.name, agent)
    cached = _memory_reads_cache.peek(key)

    if cached is not None:
        recent = (now - cached.last_read_monotonic) < _MIN_REREAD_INTERVAL_S
        if recent:
            _memory_reads_cache.touch(key)
            return cached.events
        if _log_source_identity(log_path) == cached.identity:
            _memory_reads_cache.touch(key)
            return cached.events

    queried = _query_single_agent_rows(
        log_path,
        artifacts_dir=agent.get_artifacts_dir(),
        agent_name=agent.agent_name,
    )
    if queried is None:
        if cached is not None:
            return cached.events
        return ()
    events, identity = queried
    # Rust already returns newest-first capped rows.
    capped = events[:MAX_KEPT_READS]
    _memory_reads_cache[key] = _MemoryReadsCacheEntry(
        events=capped,
        identity=identity,
        last_read_monotonic=time.monotonic(),
    )
    return capped


def load_memory_reads_for_agent_context(
    agent: Agent, *, limit: int = MAX_KEPT_READS
) -> tuple[MemoryReadDisplayEvent, ...]:
    """Return display memory-reads for an agent-session context, newest first.

    For an ordinary row with no follow-up session members this delegates to
    :func:`_load_memory_reads_for_agent` and wraps each event with no label,
    preserving the single-agent visual shape. For a session row it issues one
    targeted Rust query per log for the ordered members, de-duplicates by event id,
    sorts newest first, caps to ``MAX_KEPT_READS``, and labels each kept event
    with its producer's compact role.
    """
    from sase.ace.tui.agent_context_members import (
        build_context_members,
        context_cache_key,
    )

    members = build_context_members(agent)
    if len(members) <= 1:
        events = _load_memory_reads_for_agent(agent, limit=limit)
        return tuple(MemoryReadDisplayEvent(event=event) for event in events)

    # Resolving the old name can run git. Do it once per workspace.
    session = (agent, *agent.followup_agents)
    legacy = {
        root: legacy_audit_project_name(root)
        for root in {member.workspace_dir for member in session}
    }
    paths = dict.fromkeys(
        path
        for member in session
        for path in memory_read_log_paths_for_agent(
            member, legacy[member.workspace_dir]
        )
    )
    member_key = context_cache_key(members)
    labels = tuple(member.label for member in members)
    payload = [
        {"artifacts_dir": member.artifacts_dir, "agent_name": member.agent_name}
        for member in members
    ]
    return _merge_reads(
        [_session_log_reads(path, member_key, labels, payload) for path in paths],
        lambda item: item.event,
        limit,
    )


def _session_log_reads(
    log_path: Path,
    member_key: tuple[str, ...],
    labels: tuple[str, ...],
    payload: list[dict[str, str | None]],
) -> tuple[MemoryReadDisplayEvent, ...]:
    now = time.monotonic()
    key = (log_path.parent.name, member_key)
    cached = _memory_reads_context_cache.peek(key)

    if cached is not None:
        recent = (now - cached.last_read_monotonic) < _MIN_REREAD_INTERVAL_S
        if recent:
            _memory_reads_context_cache.touch(key)
            return cached.events
        if _log_source_identity(log_path) == cached.identity:
            _memory_reads_context_cache.touch(key)
            return cached.events

    from sase.memory._read_log_query_facade import query_memory_audit

    try:
        with locked_file(log_path.with_suffix(".lock"), fcntl.LOCK_SH):
            rows, source = query_memory_audit(
                log_path,
                members=payload,
                limit=MAX_KEPT_READS,
                deduplicate=True,
            )
    except Exception:
        if cached is not None:
            return cached.events
        return ()
    identity = _audit_source_to_identity(source)
    display = tuple(
        MemoryReadDisplayEvent(
            event=row.event,
            agent_label=labels[row.member_index]
            if 0 <= row.member_index < len(labels)
            else None,
        )
        for row in rows
    )
    capped = display[:MAX_KEPT_READS]
    _memory_reads_context_cache[key] = _MemoryReadsContextCacheEntry(
        events=capped,
        identity=identity,
        last_read_monotonic=time.monotonic(),
    )
    return capped
