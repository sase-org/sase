"""Wait-status map collection for agent completion targets."""

from __future__ import annotations

from collections.abc import Iterable
import os
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING

from sase.ace.tui._agent_completion_candidates import (
    agent_prompt_name,
    visible_clan_completion_groups,
)
from sase.ace.tui._agent_completion_wait_models import (
    AgentWaitStatusMaps,
    WaitTargetOwner,
    parse_tribe_target,
)
from sase.agent.status_buckets import (
    agent_status_bucket,
    aggregate_agent_group_bucket,
)

if TYPE_CHECKING:
    from sase.ace.tui.models import Agent
    from sase.core.wait_dependency_resolution import TribeMemberRow, TribeWaitBinding

# When an agent-session wait resolves to multiple agents, active work takes
# precedence over terminal states, and a successful terminal attempt satisfies
# the agent session.
_WAIT_DEPENDENCY_BUCKET_PRECEDENCE: tuple[str, ...] = (
    "Running",
    "Starting",
    "Queued",
    "Waiting",
    "Done",
    "Stopped",
    "Failed",
)
_WAIT_DEPENDENCY_BUCKET_RANK = {
    bucket: index for index, bucket in enumerate(_WAIT_DEPENDENCY_BUCKET_PRECEDENCE)
}

# The app's background bead warmup and the first Agents-tab paint can both
# reach this lazy import on different threads. Serialize the package import:
# its multi-module import chain can deadlock when those first imports cross.
_WAIT_RESOLUTION_IMPORT_LOCK = RLock()


def _preferred_wait_dependency_bucket(current: str | None, candidate: str) -> str:
    if current is None:
        return candidate
    current_rank = _WAIT_DEPENDENCY_BUCKET_RANK.get(
        current,
        len(_WAIT_DEPENDENCY_BUCKET_RANK),
    )
    candidate_rank = _WAIT_DEPENDENCY_BUCKET_RANK.get(
        candidate,
        len(_WAIT_DEPENDENCY_BUCKET_RANK),
    )
    return candidate if candidate_rank < current_rank else current


def collect_agent_status_buckets(agents: Iterable[Agent]) -> dict[str, str]:
    """Return prompt-referenceable agent names mapped to status buckets."""
    return collect_agent_wait_status_maps(agents).buckets


def collect_agent_wait_status_maps(
    agents: Iterable[Agent],
) -> AgentWaitStatusMaps:
    """Return wait status and identity indexes from one in-memory snapshot."""
    from sase.ace.tui.models.agent_time import wait_display_agent
    from sase.ace.tui.models._agent_session_status import (
        agent_session_roster_container,
    )

    # Imported lazily to keep the TUI startup closure lean.
    with _WAIT_RESOLUTION_IMPORT_LOCK:
        from sase.core.wait_dependency_resolution import resolve_tribe_wait_binding

    all_agents = list(agents)
    buckets: dict[str, str] = {}
    target_owners_by_artifact_dir: dict[str, WaitTargetOwner] = {}
    target_owners_by_project_timestamp: dict[tuple[str, str], WaitTargetOwner] = {}
    target_owners_by_name: dict[str, WaitTargetOwner] = {}
    project_labels: dict[str, str] = {}
    agents_by_identity: dict[object, Agent] = {}
    for agent in all_agents:
        # Synthetic clan rows carry the presented clan name for rendering, but
        # their status must come from the real member aggregate below.
        if agent.is_clan_container:
            continue
        bucket = agent_status_bucket(agent)
        project_name = _project_name(agent)
        timestamp = _agent_timestamp(agent)
        if project_name:
            display_name = getattr(agent, "project_display_name", None)
            if display_name:
                project_labels[project_name] = display_name

        # A persisted artifact can name one turn inside a session even though
        # the wait barrier belongs to the full session. Keep the concrete
        # turn's project/timestamp key, but present and bucket it as its owner.
        session_owner = agent_session_roster_container(agent)
        identity_row = session_owner or agent
        identity_owner = WaitTargetOwner(
            label=agent_prompt_name(identity_row) or identity_row.agent_name,
            bucket=agent_status_bucket(identity_row),
            identity=identity_row.identity,
            artifact_dir=getattr(agent, "artifacts_dir", None),
            project_name=project_name,
            timestamp=timestamp,
        )
        agents_by_identity.setdefault(identity_row.identity, identity_row)
        agents_by_identity.setdefault(agent.identity, agent)
        artifact_key = _normalized_artifact_dir(identity_owner.artifact_dir)
        if artifact_key is not None:
            target_owners_by_artifact_dir.setdefault(artifact_key, identity_owner)
        if project_name and timestamp:
            target_owners_by_project_timestamp.setdefault(
                (project_name, timestamp), identity_owner
            )

        named_owner = WaitTargetOwner(
            label=agent_prompt_name(agent) or agent.agent_name,
            bucket=bucket,
            identity=agent.identity,
            artifact_dir=getattr(agent, "artifacts_dir", None),
            project_name=project_name,
            timestamp=timestamp,
        )
        for name in (
            agent_prompt_name(agent),
            agent.presented_agent_name,
            agent.agent_name,
        ):
            if not name or not name.strip():
                continue
            current = buckets.get(name)
            preferred = _preferred_wait_dependency_bucket(current, bucket)
            if current is None or preferred != current:
                target_owners_by_name[name] = named_owner
            elif name not in target_owners_by_name:
                target_owners_by_name[name] = named_owner
            buckets[name] = preferred

    clan_member_statuses: dict[str, tuple[tuple[str, str], ...]] = {}
    for group in visible_clan_completion_groups(all_agents):
        # Clan names are reserved in current data. If legacy rows collide,
        # retain the real agent/session wait-target behavior.
        if group.name in buckets:
            continue
        aggregate_bucket = aggregate_agent_group_bucket(
            (member.status, agent_status_bucket(member)) for member in group.members
        )
        if aggregate_bucket is None:
            continue
        buckets[group.name] = aggregate_bucket
        clan_member_statuses[group.name] = tuple(
            (
                _clan_wait_member_label(group.name, member),
                agent_status_bucket(member),
            )
            for member in group.members
        )

    tribe_rows = _collect_tribe_member_rows(all_agents)
    stored_tribes = tuple(
        {
            tribe
            for row in tribe_rows
            for tribe in (row.tribe, row.effective_clan_tribe)
            if tribe
        }
    )
    tribe_bindings: dict[tuple[object, str], TribeWaitBinding] = {}
    for agent in all_agents:
        wait_agent = wait_display_agent(agent)
        for reference in wait_agent.waiting_for:
            tribe = parse_tribe_target(reference, stored_tribes=stored_tribes)
            if tribe is None:
                continue
            key = (wait_agent.identity, reference)
            if key in tribe_bindings:
                continue
            tribe_bindings[key] = resolve_tribe_wait_binding(
                tribe,
                tribe_rows,
                newer_than=wait_agent.raw_suffix,
                exclude_identity=wait_agent.raw_suffix,
            )

    waited_on_by = _collect_waited_on_by(
        all_agents,
        target_owners_by_artifact_dir=target_owners_by_artifact_dir,
        target_owners_by_project_timestamp=target_owners_by_project_timestamp,
        target_owners_by_name=target_owners_by_name,
        stored_tribes=stored_tribes,
    )

    return AgentWaitStatusMaps(
        buckets=buckets,
        clan_member_statuses=clan_member_statuses,
        tribe_bindings=tribe_bindings,
        target_owners_by_artifact_dir=target_owners_by_artifact_dir,
        target_owners_by_project_timestamp=target_owners_by_project_timestamp,
        target_owners_by_name=target_owners_by_name,
        project_labels=project_labels,
        agents_by_identity=agents_by_identity,
        waited_on_by=waited_on_by,
    )


def _collect_waited_on_by(
    all_agents: list[Agent],
    *,
    target_owners_by_artifact_dir: dict[str, WaitTargetOwner],
    target_owners_by_project_timestamp: dict[tuple[str, str], WaitTargetOwner],
    target_owners_by_name: dict[str, WaitTargetOwner],
    stored_tribes: tuple[str, ...],
) -> dict[object, tuple[WaitTargetOwner, ...]]:
    """Index WAITING waiters by the identity of each resolved agent target."""
    from sase.ace.tui.models.agent_time import wait_display_agent

    waiters_by_target: dict[object, list[WaitTargetOwner]] = {}
    for agent in all_agents:
        if agent.is_clan_container:
            continue
        if agent_status_bucket(agent) != "Waiting":
            continue
        wait_agent = wait_display_agent(agent)
        waiter_owner = WaitTargetOwner(
            label=agent_prompt_name(wait_agent) or wait_agent.agent_name,
            bucket="Waiting",
            identity=wait_agent.identity,
            artifact_dir=getattr(wait_agent, "artifacts_dir", None),
            project_name=_project_name(wait_agent),
            timestamp=_agent_timestamp(wait_agent),
        )
        seen: set[object] = set()
        for name in wait_agent.waiting_for:
            if parse_tribe_target(name, stored_tribes=stored_tribes) is not None:
                continue
            owner = target_owners_by_name.get(name)
            _record_waiter(waiters_by_target, seen, owner, waiter_owner)
        for target in getattr(wait_agent, "wait_identity_targets", ()) or ():
            owner = _owner_for_identity_target(
                target,
                target_owners_by_artifact_dir=target_owners_by_artifact_dir,
                target_owners_by_project_timestamp=target_owners_by_project_timestamp,
                target_owners_by_name=target_owners_by_name,
            )
            _record_waiter(waiters_by_target, seen, owner, waiter_owner)
    return {identity: tuple(waiters) for identity, waiters in waiters_by_target.items()}


def _record_waiter(
    waiters_by_target: dict[object, list[WaitTargetOwner]],
    seen: set[object],
    owner: WaitTargetOwner | None,
    waiter_owner: WaitTargetOwner,
) -> None:
    if owner is None:
        return
    if owner.identity is None or owner.identity == waiter_owner.identity:
        return
    if owner.identity in seen:
        return
    seen.add(owner.identity)
    waiters_by_target.setdefault(owner.identity, []).append(waiter_owner)


def _owner_for_identity_target(
    target: object,
    *,
    target_owners_by_artifact_dir: dict[str, WaitTargetOwner],
    target_owners_by_project_timestamp: dict[tuple[str, str], WaitTargetOwner],
    target_owners_by_name: dict[str, WaitTargetOwner],
) -> WaitTargetOwner | None:
    artifact_key = _normalized_artifact_dir(getattr(target, "artifact_dir", None))
    if artifact_key is not None:
        owner = target_owners_by_artifact_dir.get(artifact_key)
        if owner is not None:
            return owner
    project_name = getattr(target, "project_name", None)
    timestamp = _normalized_identity_timestamp(getattr(target, "timestamp", None))
    if project_name and timestamp:
        owner = target_owners_by_project_timestamp.get((project_name, timestamp))
        if owner is not None:
            return owner
    for name in (getattr(target, "name", None), getattr(target, "requested", None)):
        if isinstance(name, str) and name.strip() and name in target_owners_by_name:
            return target_owners_by_name[name]
    return None


def _normalized_identity_timestamp(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    timestamp = value.strip()
    if len(timestamp) == 14 and timestamp.isdigit():
        return timestamp
    if (
        len(timestamp) == 13
        and timestamp[6] == "_"
        and timestamp[:6].isdigit()
        and timestamp[7:].isdigit()
    ):
        return f"20{timestamp[:6]}{timestamp[7:]}"
    return timestamp


def _project_name(agent: Agent) -> str | None:
    project_file = getattr(agent, "project_file", None)
    if not project_file:
        return None
    return Path(str(project_file)).parent.name or None


def _agent_timestamp(agent: Agent) -> str | None:
    """Normalize the loaded identity suffix without resolving files on disk."""
    raw_suffix = getattr(agent, "raw_suffix", None)
    if not isinstance(raw_suffix, str) or not raw_suffix:
        return None
    timestamp = raw_suffix.rsplit("-", maxsplit=1)[-1]
    if len(timestamp) == 14 and timestamp.isdigit():
        return timestamp
    if (
        len(timestamp) == 13
        and timestamp[6] == "_"
        and timestamp[:6].isdigit()
        and timestamp[7:].isdigit()
    ):
        return f"20{timestamp[:6]}{timestamp[7:]}"
    return None


def _normalized_artifact_dir(value: object) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    return os.path.normcase(os.path.normpath(os.path.expanduser(value.strip())))


def _collect_tribe_member_rows(agents: list[Agent]) -> tuple[TribeMemberRow, ...]:
    """Project loaded agent rows into the pure tribe-binding input shape."""
    # Imported lazily to keep the TUI startup closure lean.
    from sase.core.wait_dependency_resolution import TribeMemberRow

    effective_clan_tribes: dict[tuple[str, str], set[str]] = {}
    for agent in agents:
        clan_key = _agent_clan_key(agent)
        if clan_key is None:
            continue
        tribes = effective_clan_tribes.setdefault(clan_key, set())
        if agent.clan_tribe:
            tribes.add(agent.clan_tribe)
        tribes.update(agent.clan_tribes)

    rows: list[TribeMemberRow] = []
    for agent in agents:
        if agent.is_clan_container or agent.is_workflow_child or not agent.raw_suffix:
            continue
        clan_key = _agent_clan_key(agent)
        effective_tribes = (
            effective_clan_tribes.get(clan_key, set())
            if clan_key is not None
            else set()
        )
        bucket = agent_status_bucket(agent)
        name = agent_prompt_name(agent) or agent.agent_name or agent.display_name
        clan_name = clan_key[0] if clan_key is not None else None
        clan_generation = clan_key[1] if clan_key is not None else None
        effective_values: tuple[str | None, ...] = tuple(sorted(effective_tribes)) or (
            None,
        )
        for effective_tribe in effective_values:
            rows.append(
                TribeMemberRow(
                    tribe=agent.tribe,
                    launch_timestamp=agent.raw_suffix,
                    identity=agent.raw_suffix,
                    name=name,
                    clan_name=clan_name,
                    clan_generation=clan_generation,
                    effective_clan_tribe=effective_tribe,
                    is_complete=bucket == "Done",
                    is_terminal=bucket in {"Done", "Failed"},
                )
            )
    return tuple(rows)


def _agent_clan_key(agent: Agent) -> tuple[str, str] | None:
    if not agent.agent_clan or not agent.agent_clan_generation:
        return None
    return (
        agent.presented_clan_reference_name() or agent.agent_clan,
        agent.agent_clan_generation,
    )


def _clan_wait_member_label(clan_name: str, member: Agent) -> str:
    """Return one clan member's short in-hood wait-display label."""
    name = member.presented_agent_name or member.agent_name or member.display_name
    prefix = f"{clan_name}."
    if name.startswith(prefix):
        return name[len(clan_name) :]
    return name


def agent_status_buckets_for_app(app: object | None) -> dict[str, str] | None:
    """Return known prompt-referenceable agent status buckets for a TUI app."""
    status_maps = agent_wait_status_maps_for_app(app)
    return status_maps.buckets if status_maps is not None else None


def agent_wait_status_maps_for_app(
    app: object | None,
) -> AgentWaitStatusMaps | None:
    """Return aggregate and clan-member wait statuses from one app snapshot.

    App-wide cached per roster generation plus the tribe-assignment
    generation (phase ``runtime-tick-caches``): repeated tick callers share
    one build per generation instead of rescanning the roster per clan
    container. The worker-thread arrival path keeps calling
    :func:`collect_agent_wait_status_maps` directly so worker hops never
    share UI-thread cache entries.
    """
    if app is None:
        return None
    try:
        from sase.ace.tui._agent_wait_cache import (
            cached_agent_wait_status_maps_for_app as cached_maps_for_app,
        )
    except Exception:  # noqa: BLE001 - cache is an optimization only.
        cached_maps_for_app = None  # type: ignore[assignment]
    if cached_maps_for_app is not None:
        try:
            return cached_maps_for_app(app)
        except Exception:  # noqa: BLE001 - fall back to a direct build.
            pass
    for attr_name in ("_agents_with_children", "_agents"):
        try:
            agents = getattr(app, attr_name, None)
        except Exception:
            continue
        if agents:
            return collect_agent_wait_status_maps(agents)
    return None


__all__ = [
    "agent_status_buckets_for_app",
    "agent_wait_status_maps_for_app",
    "collect_agent_status_buckets",
    "collect_agent_wait_status_maps",
]
