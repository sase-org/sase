"""Delete persisted owners for deliberate agent-name reuse."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.agent.names._registry import lookup_registered_name
from sase.agent.names._wipe_attempt import WipeFailure, wipe_retry_known_dirs
from sase.agent.names._wipe_execute import execute_wipe_plan

if TYPE_CHECKING:
    from sase.agent.names._wipe_plan import WipePlan
    from sase.agent.names._wipe_scan import WipeCatalog


@dataclass(frozen=True)
class AgentNameWipePreview:
    """Read-only view of the artifact closure a name wipe would remove."""

    artifact_dirs: tuple[str, ...] = ()
    bundle_paths: tuple[str, ...] = ()
    names: tuple[str, ...] = ()
    container_kind: str | None = None


@dataclass(frozen=True)
class AgentNameWipeResult:
    """Structured outcome for a forced-reuse name wipe."""

    target_name: str
    found: bool
    artifact_dirs_removed: tuple[str, ...] = ()
    bundle_paths_removed: tuple[str, ...] = ()
    registry_names_removed: tuple[str, ...] = ()
    dismissed_index_entries_removed: int = 0
    notifications_dismissed: int = 0
    killed_processes: int = 0
    errors: tuple[str, ...] = ()
    failures: tuple[WipeFailure, ...] = ()
    """The agents behind *errors*. They can belong to another target, because
    one agent that is not clear keeps the whole batch. Empty if no single agent
    is to blame."""
    skipped_container_kind: str | None = None
    registry_names_reassigned: tuple[str, ...] = ()
    """The names that a new agent took while this wipe was running."""

    known_dirs: frozenset[Path] = field(default=frozenset(), repr=False)
    """The agents that existed when this wipe was planned."""


@dataclass(frozen=True)
class _ResolvedWipeTarget:
    target_name: str
    owner: Mapping[str, Any] | None


def wipe_agent_name_for_reuse(
    owner_or_name: str | Mapping[str, Any],
    *,
    allow_stale_container: bool = False,
    catalog: WipeCatalog | None = None,
) -> AgentNameWipeResult:
    """Remove the previous owner of an agent name before forced reuse.

    The wipe is intentionally stronger than dismissal: artifact directories,
    dismissed bundles/index rows, notifications, workspace claims, and registry
    reservations tied to the owner and its descendants are removed so normal
    name lookup cannot rediscover the old agent. Clan and agent-session container
    reservations are never wiped because their owner paths belong to members and
    the reservations are re-derived from those members during registry rebuilds.
    ``allow_stale_container`` is reserved for callers that have already proved a
    container has no concrete members and need to remove its orphaned owner data.
    """
    return wipe_agent_names_for_reuse(
        (owner_or_name,),
        allow_stale_container=allow_stale_container,
        catalog=catalog,
    )[0]


def wipe_agent_names_for_reuse(
    owners_or_names: Sequence[str | Mapping[str, Any]],
    *,
    allow_stale_container: bool = False,
    catalog: WipeCatalog | None = None,
    approved_dirs: Mapping[str, frozenset[str]] | None = None,
) -> tuple[AgentNameWipeResult, ...]:
    """Remove previous owners for a forced-reuse cleanup batch.

    The batch shares one scan of all agents, one artifact/bundle catalog, and one
    final registry rebuild across all actionable owners. Individual
    results preserve the single-name API shape while side effects are
    deduplicated over the union of every selected closure.

    *approved_dirs* names the artifact directories that each listed target may
    remove. When the closure of one of them reaches further, nothing in the
    batch is removed.
    """

    # Planning is only needed by a wipe, so the TUI does not load it at startup.
    from sase.agent.names._registry_owners import scanned_owners_of
    from sase.agent.names._registry_sources import scan_name_sources
    from sase.agent.names._wipe_plan import build_wipe_plan, merge_wipe_plans
    from sase.agent.names._wipe_scan import load_wipe_catalog

    if not owners_or_names:
        return ()
    names = {item for item in owners_or_names if isinstance(item, str)}
    # One scan tells who owns the names and what a wipe of them reaches.
    sources = scan_name_sources() if names else None
    resolved = _resolve_wipe_targets(
        owners_or_names,
        {} if sources is None else scanned_owners_of(names, sources),
    )

    active_catalog = catalog
    plans: dict[int, WipePlan] = {}
    results: list[AgentNameWipeResult | None] = [None] * len(resolved)
    for index, target in enumerate(resolved):
        owner = target.owner
        if owner is None:
            results[index] = AgentNameWipeResult(
                target_name=target.target_name,
                found=False,
            )
            continue

        container_kind = owner.get("container_kind")
        if (
            isinstance(container_kind, str)
            and container_kind
            and not allow_stale_container
        ):
            results[index] = AgentNameWipeResult(
                target_name=target.target_name,
                found=True,
                skipped_container_kind=container_kind,
            )
            continue

        if active_catalog is None:
            active_catalog = load_wipe_catalog(sources=sources)
        plan = build_wipe_plan(owner, target.target_name, catalog=active_catalog)
        if not plan.names:
            plan.names.add(target.target_name)
        plans[index] = plan

    refusal = (
        _session_root_refusal(resolved, plans)
        or _unapproved_refusal(resolved, plans, approved_dirs or {})
        or _new_owner_refusal(resolved, plans)
    )
    if refusal is not None:
        for index in plans:
            results[index] = AgentNameWipeResult(
                target_name=resolved[index].target_name,
                found=True,
                errors=(refusal.reason,),
                failures=(refusal,),
            )
    elif plans:
        execution = execute_wipe_plan(merge_wipe_plans(tuple(plans.values())))
        single_plan = len(plans) == 1
        for index, plan in plans.items():
            target = resolved[index]
            results[index] = AgentNameWipeResult(
                target_name=target.target_name,
                found=True,
                artifact_dirs_removed=_path_result(
                    execution.artifact_dirs_removed & plan.artifact_dirs
                ),
                bundle_paths_removed=_path_result(
                    execution.bundle_paths_removed & plan.bundle_paths
                ),
                registry_names_removed=tuple(
                    sorted(execution.registry_names_removed & plan.names)
                ),
                dismissed_index_entries_removed=(
                    execution.dismissed_index_entries_removed if single_plan else 0
                ),
                notifications_dismissed=(
                    execution.notifications_dismissed if single_plan else 0
                ),
                killed_processes=execution.killed_processes if single_plan else 0,
                errors=execution.errors,
                failures=execution.failures,
                registry_names_reassigned=tuple(
                    sorted(execution.registry_names_reassigned & plan.names)
                ),
                known_dirs=plan.known_dirs | plan.artifact_dirs,
            )

    return tuple(
        result
        if result is not None
        else AgentNameWipeResult(target_name=target.target_name, found=False)
        for target, result in zip(resolved, results, strict=True)
    )


def _session_root_refusal(
    resolved: Sequence[_ResolvedWipeTarget],
    plans: Mapping[int, WipePlan],
) -> WipeFailure | None:
    """Return why the batch must not run: it would delete an unrequested session root."""
    from sase.agent.names._wipe_guard import session_root_removal_refusal

    batch_names = {resolved[index].target_name for index in plans}
    for index, plan in plans.items():
        refusal = session_root_removal_refusal(
            resolved[index].target_name, plan, batch_names
        )
        if refusal is not None:
            return _target_failure(resolved[index], refusal)
    return None


def _unapproved_refusal(
    resolved: Sequence[_ResolvedWipeTarget],
    plans: Mapping[int, WipePlan],
    approved_dirs: Mapping[str, frozenset[str]],
) -> WipeFailure | None:
    """Return why the batch must not run: it would delete an unlisted turn."""
    from sase.agent.names._wipe_guard import unapproved_removal_refusal

    for index, plan in plans.items():
        name = resolved[index].target_name
        if name not in approved_dirs:
            continue
        refusal = unapproved_removal_refusal(name, plan, approved_dirs[name])
        if refusal is not None:
            return _target_failure(resolved[index], refusal)
    return None


def _new_owner_refusal(
    resolved: Sequence[_ResolvedWipeTarget],
    plans: Mapping[int, WipePlan],
) -> WipeFailure | None:
    """Return why a retry must not run: a new agent took one of the names."""
    known_dirs = wipe_retry_known_dirs()
    if known_dirs is None:
        return None
    from sase.agent.names._wipe_guard import new_owner_refusal

    for index, plan in plans.items():
        refusal = new_owner_refusal(resolved[index].target_name, plan, known_dirs)
        if refusal is not None:
            return _target_failure(resolved[index], refusal)
    return None


def _target_failure(target: _ResolvedWipeTarget, reason: str) -> WipeFailure:
    directory = None if target.owner is None else target.owner.get("artifacts_dir")
    return WipeFailure(target.target_name, _str_or_empty(directory), reason)


def _resolve_wipe_targets(
    owners_or_names: Sequence[str | Mapping[str, Any]],
    owners: Mapping[str, Mapping[str, Any]],
) -> tuple[_ResolvedWipeTarget, ...]:
    resolved: list[_ResolvedWipeTarget] = []
    for item in owners_or_names:
        if isinstance(item, str):
            resolved.append(
                _ResolvedWipeTarget(target_name=item, owner=owners.get(item))
            )
        else:
            resolved.append(
                _ResolvedWipeTarget(
                    target_name=_str_or_empty(item.get("name")),
                    owner=item,
                )
            )
    return tuple(resolved)


def preview_agent_name_wipe(name: str) -> AgentNameWipePreview:
    """Return the wipe closure for *name* without mutating any state."""
    from sase.agent.names._wipe_plan import build_wipe_plan

    owner = lookup_registered_name(name)
    if owner is None:
        return AgentNameWipePreview()

    raw_kind = owner.get("container_kind")
    container_kind = raw_kind if isinstance(raw_kind, str) and raw_kind else None
    plan = build_wipe_plan(owner, name)
    if not plan.names:
        plan.names.add(name)
    return AgentNameWipePreview(
        artifact_dirs=tuple(sorted(str(path) for path in plan.artifact_dirs)),
        bundle_paths=tuple(sorted(str(path) for path in plan.bundle_paths)),
        names=tuple(sorted(plan.names)),
        container_kind=container_kind,
    )


def _path_result(paths: set[Path]) -> tuple[str, ...]:
    return tuple(sorted(str(path) for path in paths))


def _str_or_empty(value: Any) -> str:
    return value if isinstance(value, str) else ""
