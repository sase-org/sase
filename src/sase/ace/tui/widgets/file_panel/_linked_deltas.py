"""Linked-repository DELTAS computation for active agents."""

from __future__ import annotations

import os
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime
from threading import Lock
from typing import Any, NamedTuple

from sase.agent.status_buckets import agent_status_bucket
from sase.ace.patch.models import DeltaEntry
from sase.core.time import local_now
from sase.linked_repos import OpenedRepoKind
from sase.vcs_provider import VCSProviderNotFoundError

from ...models.agent import Agent, LinkedRepoMetadata
from ...models._projected_record import resolve_linked_repos
from ._diff import (
    DIFF_CACHE_TTL_SECONDS,
    git_index_signature_for_live_diff,
    resolve_agent_diff_source,
    resolve_vcs_provider_for_live_diff,
)

LINKED_DELTAS_REFRESH_INTERVAL_SECONDS = DIFF_CACHE_TTL_SECONDS


@dataclass(frozen=True)
class LinkedDeltaGroup:
    """Delta entries for one opened repository workspace."""

    repo_name: str
    workspace_dir: str
    entries: tuple[DeltaEntry, ...]
    diff_text: str = ""
    fetched_at: datetime | None = None
    kind: OpenedRepoKind = "linked"


LinkedDeltaCacheKey = tuple[
    tuple[object, ...],  # agent.identity
    str,  # repo name
    str,  # workspace_dir
    OpenedRepoKind,  # repository kind
    str,  # VCS provider name
    tuple[int, int] | None,  # .git/index (mtime_ns, size)
    int,  # TTL bucket
]

# Every key below either carries a TTL bucket that changes each second
# (``_linked_diff_text_cache``, ``_linked_delta_cache``) or is keyed by
# agent identity and never pruned when an agent finishes and drops off the
# list (``_selected_agent_linked_delta_cache``). Left uncapped these grow for
# the life of the process; see sase-zn.9.3 heap attribution.
_LINKED_DELTA_CACHE_MAX = 128

_linked_diff_text_cache: dict[LinkedDeltaCacheKey, str | None] = {}
_linked_delta_cache: dict[LinkedDeltaCacheKey, LinkedDeltaGroup | None] = {}
# LRU (not plain FIFO): an actively-selected agent rewrites its own identity
# slot roughly once per TTL window for as long as it stays selected, so
# oldest-inserted eviction would evict the busiest live agent first. Both
# dicts are always written together under the same identity key and are kept
# in the same order, so evicting by identity keeps them in sync.
_selected_agent_linked_delta_cache: OrderedDict[
    tuple[object, ...], tuple[LinkedDeltaGroup, ...]
] = OrderedDict()
_selected_agent_cache_monotonic: OrderedDict[tuple[object, ...], float] = OrderedDict()
_linked_delta_cache_lock = Lock()


def _evict_oldest(cache: dict[Any, Any], max_size: int) -> None:
    """Drop the oldest (FIFO) entries once *cache* exceeds *max_size*.

    Only safe for TTL-bucketed caches where a key is written at most once and
    never re-touched, so insertion order and staleness coincide. Callers must
    hold ``_linked_delta_cache_lock`` already.
    """
    while len(cache) > max_size:
        cache.pop(next(iter(cache)))


def _touch_selected_agent_identity(identity: tuple[object, ...]) -> None:
    """Move *identity*'s slot to most-recently-used in both LRU caches.

    Callers must hold ``_linked_delta_cache_lock`` already.
    """
    if identity in _selected_agent_linked_delta_cache:
        _selected_agent_linked_delta_cache.move_to_end(identity)
    if identity in _selected_agent_cache_monotonic:
        _selected_agent_cache_monotonic.move_to_end(identity)


def _evict_oldest_selected_agent_identities() -> None:
    """Drop least-recently-used identities once over the shared cap.

    Callers must hold ``_linked_delta_cache_lock`` already.
    """
    while len(_selected_agent_linked_delta_cache) > _LINKED_DELTA_CACHE_MAX:
        _selected_agent_linked_delta_cache.popitem(last=False)
    while len(_selected_agent_cache_monotonic) > _LINKED_DELTA_CACHE_MAX:
        _selected_agent_cache_monotonic.popitem(last=False)


def _agent_allows_linked_deltas(agent: Agent) -> bool:
    return agent_status_bucket(resolve_agent_diff_source(agent)) not in {
        "Done",
        "Failed",
    }


def _existing_workspace_dir(workspace_dir: str) -> str | None:
    expanded = os.path.expanduser(workspace_dir)
    if not os.path.isdir(expanded):
        return None
    return os.path.normpath(expanded)


def _normalized_workspace_dir(workspace_dir: str) -> str | None:
    if not workspace_dir.strip():
        return None
    return os.path.normpath(os.path.expanduser(workspace_dir))


class _LinkedWorkspaceCandidate(NamedTuple):
    repo_name: str
    workspace_dir: str
    kind: OpenedRepoKind = "linked"


def _linked_metadata_agents(agent: Agent) -> tuple[Agent, ...]:
    source = resolve_agent_diff_source(agent)
    if source is agent:
        return (agent,)
    return (agent, source)


def _workspace_linked_repos(agent: Agent) -> tuple[LinkedRepoMetadata, ...]:
    repos: list[LinkedRepoMetadata] = []
    seen: set[tuple[str, str]] = set()
    for metadata_agent in _linked_metadata_agents(agent):
        for repo in resolve_linked_repos(metadata_agent):
            workspace_dir = _normalized_workspace_dir(repo.workspace_dir)
            if workspace_dir is None:
                continue
            key = (repo.name, workspace_dir)
            if key in seen:
                continue
            seen.add(key)
            repos.append(
                LinkedRepoMetadata(
                    name=repo.name,
                    workspace_dir=workspace_dir,
                )
            )
    return tuple(repos)


def _has_possible_opened_workspace_markers(agent: Agent) -> bool:
    if agent.artifacts_dir:
        return True
    return any(bool(child.artifacts_dir) for child in agent.followup_agents)


def _eligible_static_linked_repos(agent: Agent) -> tuple[LinkedRepoMetadata, ...]:
    if not _agent_allows_linked_deltas(agent):
        return ()
    return _workspace_linked_repos(agent)


def _eligible_linked_workspace_candidates(
    agent: Agent,
) -> tuple[_LinkedWorkspaceCandidate, ...]:
    if not _agent_allows_linked_deltas(agent):
        return ()

    candidates: list[_LinkedWorkspaceCandidate] = []
    seen: set[tuple[str, str]] = set()

    def add(
        repo_name: str,
        workspace_dir: str,
        kind: OpenedRepoKind = "linked",
    ) -> None:
        normalized = _normalized_workspace_dir(workspace_dir)
        if normalized is None:
            return
        key = (repo_name, normalized)
        if key in seen:
            return
        seen.add(key)
        candidates.append(_LinkedWorkspaceCandidate(repo_name, normalized, kind))

    for repo in _workspace_linked_repos(agent):
        add(repo.name, repo.workspace_dir)

    from sase.linked_repos import sidecar_repo_clone_dir

    for metadata_agent in _linked_metadata_agents(agent):
        if not metadata_agent.workspace_dir:
            continue
        for kind in _workspace_sidecar_roles(metadata_agent.workspace_dir):
            workspace_dir = sidecar_repo_clone_dir(
                metadata_agent.workspace_dir,
                kind,
            )
            if os.path.isdir(workspace_dir) and os.path.exists(
                os.path.join(workspace_dir, ".git")
            ):
                add(kind, workspace_dir)

    try:
        from sase.ace.tui.opened_workspaces import (
            load_opened_workspaces_for_agent_context,
        )

        # An observed checkout's changes belong to another agent.
        opened_events = load_opened_workspaces_for_agent_context(
            agent, include_observed=False
        )
    except Exception:
        opened_events = ()

    for event in opened_events:
        add(event.name, event.workspace_dir, event.kind)

    return tuple(sorted(candidates, key=lambda candidate: candidate.kind == "external"))


def _workspace_sidecar_roles(workspace_dir: str) -> tuple[str, ...]:
    from sase.sdd.store import BEADS_SIDECAR_ROLE, PLANS_SIDECAR_ROLE

    try:
        from sase.sdd.store import resolve_sdd_store

        store_roles = resolve_sdd_store(workspace_dir, 1).split_sidecar_roles()
    except (OSError, RuntimeError, ValueError):
        store_roles = ()
    return tuple(dict.fromkeys((PLANS_SIDECAR_ROLE, BEADS_SIDECAR_ROLE, *store_roles)))


def should_refresh_linked_delta_groups(agent: Agent) -> bool:
    """Return whether a worker should refresh linked delta data for *agent*.

    This is intentionally an in-memory decision so the render path can ask it
    without touching Git or the filesystem.
    """
    if not _agent_allows_linked_deltas(agent):
        return False
    has_workspace = any(
        bool(metadata_agent.workspace_dir)
        for metadata_agent in _linked_metadata_agents(agent)
    )
    if (
        not _eligible_static_linked_repos(agent)
        and not _has_possible_opened_workspace_markers(agent)
        and not has_workspace
    ):
        return False

    identity = agent.identity
    with _linked_delta_cache_lock:
        last_refresh = _selected_agent_cache_monotonic.get(identity)
        _touch_selected_agent_identity(identity)
    if last_refresh is None:
        return True
    return (time.monotonic() - last_refresh) >= LINKED_DELTAS_REFRESH_INTERVAL_SECONDS


def get_cached_linked_delta_groups(agent: Agent) -> tuple[LinkedDeltaGroup, ...]:
    """Return cached linked delta groups for *agent* without doing I/O."""
    if not _agent_allows_linked_deltas(agent):
        return ()
    with _linked_delta_cache_lock:
        result = _selected_agent_linked_delta_cache.get(agent.identity, ())
        _touch_selected_agent_identity(agent.identity)
        return result


def _cache_key(
    agent: Agent,
    repo_name: str,
    workspace_dir: str,
    kind: OpenedRepoKind,
) -> tuple[LinkedDeltaCacheKey, object] | None:
    try:
        provider = resolve_vcs_provider_for_live_diff(workspace_dir)
    except VCSProviderNotFoundError:
        return None
    provider_name = type(provider).__name__
    fingerprint = git_index_signature_for_live_diff(workspace_dir)
    ttl_bucket = int(time.time() // DIFF_CACHE_TTL_SECONDS)
    return (
        (
            agent.identity,
            repo_name,
            workspace_dir,
            kind,
            provider_name,
            fingerprint,
            ttl_bucket,
        ),
        provider,
    )


def _compute_repo_group(
    agent: Agent,
    repo_name: str,
    workspace_dir: str,
    kind: OpenedRepoKind,
) -> LinkedDeltaGroup | None:
    keyed_provider = _cache_key(agent, repo_name, workspace_dir, kind)
    if keyed_provider is None:
        return None
    key, provider = keyed_provider

    with _linked_delta_cache_lock:
        if key in _linked_delta_cache:
            return _linked_delta_cache[key]

    diff_text = _fetch_repo_diff_text(key, provider, workspace_dir)
    if not diff_text:
        with _linked_delta_cache_lock:
            _linked_delta_cache[key] = None
            _evict_oldest(_linked_delta_cache, _LINKED_DELTA_CACHE_MAX)
        return None

    from ..prompt_panel._agent_deltas import (
        parse_unified_diff_deltas,
        visible_agent_delta_entries,
    )

    entries = tuple(visible_agent_delta_entries(parse_unified_diff_deltas(diff_text)))
    group = (
        LinkedDeltaGroup(
            repo_name=repo_name,
            workspace_dir=workspace_dir,
            entries=entries,
            diff_text=diff_text,
            fetched_at=local_now(),
            kind=kind,
        )
        if entries
        else None
    )
    with _linked_delta_cache_lock:
        _linked_delta_cache[key] = group
        _evict_oldest(_linked_delta_cache, _LINKED_DELTA_CACHE_MAX)
    return group


def _fetch_repo_diff_text(
    key: LinkedDeltaCacheKey,
    provider: object,
    workspace_dir: str,
) -> str | None:
    with _linked_delta_cache_lock:
        if key in _linked_diff_text_cache:
            return _linked_diff_text_cache[key]

    try:
        has_changes_ok, changes = provider.has_local_changes(workspace_dir)  # type: ignore[attr-defined]
    except Exception:
        return None
    if not has_changes_ok or not changes:
        with _linked_delta_cache_lock:
            _linked_diff_text_cache[key] = None
            _evict_oldest(_linked_diff_text_cache, _LINKED_DELTA_CACHE_MAX)
        return None

    try:
        _, diff_text = provider.diff_with_untracked(workspace_dir, timeout=10)  # type: ignore[attr-defined]
    except Exception:
        return None
    if not diff_text:
        with _linked_delta_cache_lock:
            _linked_diff_text_cache[key] = None
            _evict_oldest(_linked_diff_text_cache, _LINKED_DELTA_CACHE_MAX)
        return None

    with _linked_delta_cache_lock:
        _linked_diff_text_cache[key] = diff_text
        _evict_oldest(_linked_diff_text_cache, _LINKED_DELTA_CACHE_MAX)
    return diff_text


def linked_agent_file_change_hint(agent: Agent) -> bool | None:
    """Return whether live linked workspaces have real edits for *agent*."""
    candidates = _eligible_linked_workspace_candidates(agent)
    if not candidates:
        return None

    from ...models._diff_badge import diff_text_has_real_edits

    saw_probe = False
    for candidate in candidates:
        workspace_dir = _existing_workspace_dir(candidate.workspace_dir)
        if workspace_dir is None:
            continue
        keyed_provider = _cache_key(
            agent,
            candidate.repo_name,
            workspace_dir,
            candidate.kind,
        )
        if keyed_provider is None:
            continue
        key, provider = keyed_provider
        diff_text = _fetch_repo_diff_text(key, provider, workspace_dir)
        saw_probe = True
        if diff_text and diff_text_has_real_edits(diff_text):
            return True
    return False if saw_probe or candidates else None


def compute_linked_delta_groups(agent: Agent) -> tuple[LinkedDeltaGroup, ...]:
    """Compute linked-repo delta groups for *agent*.

    This function may shell out through the VCS provider and must run off the
    Textual event loop.
    """
    groups: list[LinkedDeltaGroup] = []
    for candidate in _eligible_linked_workspace_candidates(agent):
        workspace_dir = _existing_workspace_dir(candidate.workspace_dir)
        if workspace_dir is None:
            continue
        group = _compute_repo_group(
            agent,
            candidate.repo_name,
            workspace_dir,
            candidate.kind,
        )
        if group is not None and group.entries:
            groups.append(group)

    result = tuple(groups)
    with _linked_delta_cache_lock:
        _selected_agent_linked_delta_cache[agent.identity] = result
        _selected_agent_cache_monotonic[agent.identity] = time.monotonic()
        _touch_selected_agent_identity(agent.identity)
        _evict_oldest_selected_agent_identities()
    return result
