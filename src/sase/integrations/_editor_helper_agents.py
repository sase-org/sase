"""Read-only, kind-aware agent catalog for editor completion clients."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sase.integrations._editor_helper_agent_plans import (
        AgentSessionPlanPreviewResult,
    )

from sase.agent.status_buckets import (
    aggregate_agent_group_status,
    aggregate_clan_member_status,
    status_bucket_for_values,
    valid_status_bucket,
)
from sase.agent.stopped_done import stopped_done_status
from sase.monitor_state import is_monitor_member_role, status_is_live_monitor_label
from sase.monitor_status import (
    DEFAULT_MONITOR_STOP_STATUS,
    clamp_monitor_status_or_default,
)

_BEAD_CATALOG_LIMIT = 500
_BEAD_STATUS_RANK = {
    "in_progress": 0,
    "claimed": 1,
    "ready": 2,
    "open": 3,
    "snoozed": 4,
}


@dataclass(frozen=True)
class _CatalogMember:
    name: str
    artifact_dir: str
    timestamp: str
    parent_timestamp: str | None
    agent_session: str | None
    clan: str | None
    clan_generation: str | None
    clan_tribe: str | None
    tribe: str | None
    agent_tab: str | None = None
    status: str = "RUNNING"
    status_bucket: str | None = None
    is_monitor: bool = False
    live_monitor: bool = False

    @property
    def effective_bucket(self) -> str:
        return self.status_bucket or status_bucket_for_values(self.status)


def agent_catalog_response(request: dict[str, Any]) -> dict[str, Any]:
    """Return a fresh, de-duplicated catalog of prompt reference targets."""
    if request.get("schema_version") != 1:
        raise ValueError("unsupported agent-catalog schema_version")

    from sase.agent.running_listing import list_all_agents
    from sase.project_display_names import project_display_name_for

    agents = list_all_agents()
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for agent in agents:
        name = (agent.name or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        project = project_display_name_for(agent.project)
        detail = " · ".join(part for part in (agent.status, project) if part)
        entries.append(
            {
                "name": name,
                "status": agent.status,
                "project": project,
                "kind": "monitor" if getattr(agent, "is_monitor", False) else "agent",
                "member_count": 1,
                "detail": detail,
            }
        )
    try:
        entries.extend(_proc_catalog_entries())
    except Exception:
        pass

    # New list results carry the exact artifact snapshot used above. Tests and
    # mixed-version integrations may still provide an ordinary list, which
    # intentionally degrades to the historical flat agent catalog.
    snapshot = getattr(agents, "artifact_snapshot", None)
    if snapshot is not None:
        try:
            entries.extend(_derive_group_entries(snapshot, agents))
        except Exception:
            # Group metadata is additive. A malformed legacy record, tribe file,
            # or unavailable group resolver must never hide real agents.
            pass

    try:
        beads = _bead_catalog_entries(request)
    except Exception:
        beads = []

    return {
        "schema_version": 1,
        "status": "ok",
        "message": "",
        "entries": entries,
        **({"beads": beads} if beads else {}),
    }


def _bead_catalog_entries(request: dict[str, Any]) -> list[dict[str, Any]]:
    """Return bounded open-bead rows, or an empty list on any store failure."""
    try:
        from sase.bead.store_locator import open_bead_candidates_for_project
        from sase.project_display_names import project_display_name_for
        from sase.macro.project_identity import get_known_project_workspaces
    except Exception:
        return []

    projects: list[str] = []
    requested = str(request.get("project") or "").strip()
    if requested:
        projects.append(requested)
    try:
        known = list(get_known_project_workspaces())
    except Exception:
        known = []
    for project in known:
        if project not in projects:
            projects.append(project)

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for project in projects:
        try:
            issues = open_bead_candidates_for_project(project)
        except Exception:
            continue
        if not issues:
            continue
        try:
            display = project_display_name_for(project)
        except Exception:
            display = project
        for issue in issues:
            bead_id = (getattr(issue, "id", "") or "").strip()
            if not bead_id or bead_id in seen:
                continue
            seen.add(bead_id)
            status = getattr(issue.status, "value", issue.status)
            type_label = getattr(issue.issue_type, "value", issue.issue_type)
            rows.append(
                {
                    "id": bead_id,
                    "title": getattr(issue, "title", "") or "",
                    "status": str(status or ""),
                    "type_label": str(type_label or ""),
                    "created_at": getattr(issue, "created_at", "") or "",
                    "updated_at": getattr(issue, "updated_at", "") or "",
                    "task_type": getattr(issue, "task_type", "") or "",
                    "project": display,
                }
            )
            if len(rows) >= _BEAD_CATALOG_LIMIT:
                break
        if len(rows) >= _BEAD_CATALOG_LIMIT:
            break

    rows.sort(key=lambda row: row["id"])
    rows.sort(key=lambda row: row["updated_at"], reverse=True)
    rows.sort(
        key=lambda row: _BEAD_STATUS_RANK.get(row["status"], len(_BEAD_STATUS_RANK))
    )
    return rows[:_BEAD_CATALOG_LIMIT]


def _proc_catalog_entries() -> list[dict[str, Any]]:
    """Return prompt-owned named proc rows for hold-target completion."""
    from sase.procs import is_named_proc_row, read_procs
    from sase.project_display_names import project_display_name_for

    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for proc in read_procs():
        if not is_named_proc_row(proc):
            continue
        name = (proc.shell_name or proc.label or "").strip()
        if not name or name in seen:
            continue
        seen.add(name)
        project = project_display_name_for(proc.project) if proc.project else ""
        status = proc.status.upper()
        detail = " · ".join(part for part in (status, project) if part)
        rows.append(
            {
                "name": name,
                "status": status,
                "project": project,
                "kind": "proc",
                "member_count": 1,
                "detail": detail,
            }
        )
    return rows


def _derive_group_entries(snapshot: Any, agents: Iterable[Any]) -> list[dict[str, Any]]:
    members = _catalog_members(snapshot, agents)
    hoods = _hood_entries(members)
    agent_sessions = _agent_session_entries(members, snapshot)
    clans, clan_members = _clan_entries(members)
    tribes = _tribe_entries(members, clan_members)
    tabs = _tab_entries(members)
    return [*hoods, *agent_sessions, *clans, *tribes, *tabs]


def _catalog_members(snapshot: Any, agents: Iterable[Any]) -> list[_CatalogMember]:
    from sase.agent.running_listing import record_status_bucket
    from sase.core.agent_clan_context import (
        clan_context_by_key,
        clan_context_for,
        effective_clan_attributes,
    )
    from sase.core.agent_tribe import load_raw_agent_tribes
    from sase.plan_chain import agent_session_base

    listed = {
        agent.artifacts_dir: agent
        for agent in agents
        if getattr(agent, "artifacts_dir", None)
    }
    persisted_tribes = load_raw_agent_tribes()
    clan_contexts = clan_context_by_key(getattr(snapshot, "clan_context", ()))
    members: list[_CatalogMember] = []
    for record in snapshot.records:
        meta = record.agent_meta
        if meta is None:
            continue
        name = (meta.name or "").strip()
        if not name:
            continue

        agent_session = (meta.agent_session or "").strip() or agent_session_base(name)
        clan = (meta.agent_clan or "").strip() or None
        if clan is None and meta.agent_session_parallel and meta.agent_session:
            clan = meta.agent_session
        generation = None
        if clan is not None:
            generation = (
                (meta.agent_clan_generation or "").strip()
                or meta.parent_timestamp
                or record.timestamp
            )

        cl_name = (
            getattr(meta, "patch_name", None)
            or meta.cl_name
            or meta.changespec_name
            or (
                getattr(record.done, "patch_name", None)
                if record.done is not None
                else None
            )
            or (record.done.cl_name if record.done is not None else None)
        )
        persisted_tribe = _persisted_tribe_for_record(
            persisted_tribes,
            cl_name=cl_name,
            timestamp=record.timestamp,
        )
        context = clan_context_for(
            clan_contexts,
            agent_clan=clan,
            agent_clan_generation=meta.agent_clan_generation,
        )
        clan_tribe, _ = effective_clan_attributes(
            declared_tribe=meta.clan_tribe,
            declared_summary=meta.clan_summary,
            context=context,
        )
        # An unlisted monitor still records its state, so a finished one whose
        # stop label reads ``INTERRUPTED`` does not count as stopped here.
        listing = listed.get(record.artifact_dir)
        members.append(
            _CatalogMember(
                name=name,
                artifact_dir=record.artifact_dir,
                timestamp=record.timestamp,
                parent_timestamp=meta.parent_timestamp,
                agent_session=agent_session,
                clan=clan,
                clan_generation=generation,
                clan_tribe=clan_tribe,
                tribe=persisted_tribe or ((meta.tribe or "").strip() or None),
                agent_tab=(getattr(meta, "agent_tab", None) or "").strip() or None,
                status=(listing.status if listing else None) or _record_status(record),
                status_bucket=(
                    valid_status_bucket(listing.status_bucket)
                    if listing
                    else record_status_bucket(None, meta, record.done)
                ),
                is_monitor=is_monitor_member_role(
                    meta.agent_session_role,
                    meta.role_suffix,
                ),
                live_monitor=listing is not None
                and status_is_live_monitor_label(
                    listing.status,
                    start_status=listing.monitor_start_status,
                    stop_status=listing.monitor_stop_status,
                    monitor_state=listing.monitor_state,
                ),
            )
        )
    return members


def _persisted_tribe_for_record(
    tribes: dict[tuple[str, str, str | None], str],
    *,
    cl_name: str | None,
    timestamp: str,
) -> str | None:
    if not cl_name:
        return None
    return next(
        (
            tribe
            for (_agent_type, stored_cl, suffix), tribe in tribes.items()
            if stored_cl == cl_name and suffix == timestamp
        ),
        None,
    )


def _record_status(record: Any) -> str:
    done = record.done
    if record.has_done_marker and done is not None:
        stopped = stopped_done_status(done)
        if stopped is not None:
            return stopped
        if done.outcome == "monitored":
            meta = record.agent_meta
            meta_turn = meta.agent_session_turn if meta is not None else None
            monitor_stop_status = (
                meta_turn.stop_status
                if meta_turn is not None and meta_turn.kind == "monitor"
                else None
            )
            return clamp_monitor_status_or_default(
                done.status_label or monitor_stop_status,
                default=DEFAULT_MONITOR_STOP_STATUS,
            )
        if done.outcome in {"failed", "epic_launch_failed"}:
            return "FAILED"
        return "DONE"
    from sase.agent.running_listing import active_status_for_record

    return active_status_for_record(record)


def _agent_session_entries(
    members: list[_CatalogMember],
    snapshot: Any,
) -> list[dict[str, Any]]:
    grouped: dict[str, list[_CatalogMember]] = {}
    for member in members:
        if member.agent_session:
            grouped.setdefault(member.agent_session, []).append(member)

    pending: list[tuple[str, list[_CatalogMember]]] = []
    for agent_session, known_members in grouped.items():
        generation = _newest_agent_session_generation(known_members)
        if generation:
            pending.append((agent_session, generation))

    enrichments = _agent_session_plan_enrichments(pending, snapshot)
    entries: list[dict[str, Any]] = []
    for agent_session, generation in pending:
        count = len(generation)
        entry: dict[str, Any] = {
            "name": agent_session,
            "kind": "session",
            "member_count": count,
            "detail": f"session · {count} {_members_label(count)}",
        }
        result = enrichments.get(agent_session)
        if result is not None:
            try:
                _apply_agent_session_plan_preview(
                    entry,
                    result,
                    count=count,
                    status=_aggregate_status(member.status for member in generation),
                )
            except Exception:
                pass
        entries.append(entry)
    return entries


def _hood_entries(members: list[_CatalogMember]) -> list[dict[str, Any]]:
    newest_by_name: dict[str, _CatalogMember] = {}
    for member in members:
        previous = newest_by_name.get(member.name)
        if previous is None or member.timestamp > previous.timestamp:
            newest_by_name[member.name] = member

    hoods: dict[str, list[_CatalogMember]] = {}
    for member in newest_by_name.values():
        if member.is_monitor:
            continue
        try:
            from sase.core.agent_identity_facade import agent_name_ancestors

            ancestors = agent_name_ancestors(member.name)
        except Exception:
            ancestors = ()
        for hood in ancestors:
            hoods.setdefault(hood, []).append(member)

    entries: list[dict[str, Any]] = []
    for hood, hood_members in hoods.items():
        count = len(hood_members)
        status = _aggregate_status(member.status for member in hood_members)
        entries.append(
            {
                "name": hood,
                "kind": "hood",
                "member_count": count,
                "status": status,
                "detail": (
                    f"hood · {count} {_members_label(count)}"
                    + (f" · {status}" if status else "")
                ),
            }
        )
    return entries


def _agent_session_plan_enrichments(
    pending: list[tuple[str, list[_CatalogMember]]],
    snapshot: Any,
) -> dict[str, AgentSessionPlanPreviewResult]:
    from sase.integrations._editor_helper_agent_plans import (
        enrich_catalog_agent_sessions,
    )

    try:
        return enrich_catalog_agent_sessions(
            snapshot,
            [
                (
                    agent_session,
                    tuple(
                        (member.artifact_dir, member.timestamp) for member in generation
                    ),
                )
                for agent_session, generation in pending
            ],
        )
    except Exception:
        return {}


def _apply_agent_session_plan_preview(
    entry: dict[str, Any],
    result: AgentSessionPlanPreviewResult,
    *,
    count: int,
    status: str,
) -> None:
    from sase.agent_session_plan_preview import (
        agent_session_plan_preview_detail,
        agent_session_plan_preview_documentation,
    )

    fallback = result.fallback_title
    detail = agent_session_plan_preview_detail(
        result.preview,
        fallback_title=fallback,
    )
    if detail:
        entry["detail"] = detail
    elif fallback:
        entry["detail"] = f"session · {count} {_members_label(count)} · {fallback}"
    documentation = agent_session_plan_preview_documentation(
        result.preview,
        fallback_title=fallback,
    )
    if not documentation:
        return
    footer = f"session · {count} {_members_label(count)} · {status}"
    entry["documentation"] = f"{documentation}\n\n---\n\n{footer}"


def _newest_agent_session_generation(
    members: list[_CatalogMember],
) -> list[_CatalogMember]:
    roots = [member for member in members if member.parent_timestamp is None]
    if not roots:
        return sorted(members, key=lambda member: member.timestamp)
    root = max(roots, key=lambda member: member.timestamp)
    generation = [root]
    timestamps = {root.timestamp}
    remaining = [member for member in members if member is not root]
    while remaining:
        attached = [
            member for member in remaining if member.parent_timestamp in timestamps
        ]
        if not attached:
            break
        generation.extend(attached)
        timestamps.update(member.timestamp for member in attached)
        remaining = [member for member in remaining if member not in attached]
    return sorted(generation, key=lambda member: member.timestamp)


def _clan_entries(
    members: list[_CatalogMember],
) -> tuple[list[dict[str, Any]], dict[str, list[_CatalogMember]]]:
    grouped: dict[str, list[_CatalogMember]] = {}
    for member in members:
        if member.clan:
            grouped.setdefault(member.clan, []).append(member)

    newest: dict[str, list[_CatalogMember]] = {}
    entries: list[dict[str, Any]] = []
    for clan, known_members in grouped.items():
        generation = max(member.clan_generation or "" for member in known_members)
        generation_members = [
            member
            for member in known_members
            if (member.clan_generation or "") == generation
        ]
        if not generation_members:
            continue
        newest[clan] = generation_members
        count = len(generation_members)
        status = (
            aggregate_clan_member_status(
                [
                    (member.status, member.effective_bucket, member.live_monitor)
                    for member in generation_members
                ]
            )
            or "RUNNING"
        )
        entries.append(
            {
                "name": clan,
                "kind": "clan",
                "member_count": count,
                "status": status,
                "detail": (
                    f"clan · {count} {_members_label(count)}"
                    + (f" · {status}" if status else "")
                ),
            }
        )
    return entries, newest


def _aggregate_status(statuses: Iterable[str]) -> str:
    return aggregate_agent_group_status(statuses) or "RUNNING"


def _tribe_entries(
    members: list[_CatalogMember],
    clans: dict[str, list[_CatalogMember]],
) -> list[dict[str, Any]]:
    tribe_agents: dict[str, set[str]] = {}
    newest_by_name: dict[str, _CatalogMember] = {}
    for member in members:
        previous = newest_by_name.get(member.name)
        if previous is None or member.timestamp > previous.timestamp:
            newest_by_name[member.name] = member
    for member in newest_by_name.values():
        if member.tribe and not member.is_monitor:
            tribe_agents.setdefault(member.tribe, set()).add(member.name)

    tribe_clans: dict[str, set[str]] = {}
    for clan, clan_members in clans.items():
        for tribe in _effective_clan_tribes(clan, clan_members):
            tribe_clans.setdefault(tribe, set()).add(clan)

    ordered_tribes = dict.fromkeys([*tribe_agents, *tribe_clans])
    entries: list[dict[str, Any]] = []
    for tribe in ordered_tribes:
        agent_count = len(tribe_agents.get(tribe, set()))
        clan_count = len(tribe_clans.get(tribe, set()))
        member_count = agent_count + clan_count
        if member_count == 0:
            continue
        detail_parts = ["tribe"]
        if agent_count:
            detail_parts.append(
                f"{agent_count} {'agent' if agent_count == 1 else 'agents'}"
            )
        if clan_count:
            detail_parts.append(
                f"{clan_count} {'clan' if clan_count == 1 else 'clans'}"
            )
        entries.append(
            {
                "name": f"@{tribe}",
                "kind": "tribe",
                "member_count": member_count,
                "detail": " · ".join(detail_parts),
            }
        )
    return entries


def _tab_entries(members: list[_CatalogMember]) -> list[dict[str, Any]]:
    tabs: dict[str, set[str]] = {}
    for member in members:
        if member.is_monitor:
            continue
        key = member.agent_tab if member.agent_tab else "main"
        tabs.setdefault(key, set()).add(member.name)
    if "main" not in tabs:
        tabs["main"] = set()
    entries: list[dict[str, Any]] = []
    for tab in sorted(tabs):
        names = tabs[tab]
        entries.append(
            {
                "name": tab,
                "kind": "tab",
                "member_count": len(names),
                "detail": "tab",
            }
        )
    return entries


def _effective_clan_tribes(
    clan: str,
    members: list[_CatalogMember],
) -> tuple[str, ...]:
    explicit = [member for member in members if member.clan_tribe]
    if explicit:
        try:
            from sase.core.agent_clan_tribe import (
                ClanTribeMemberWire,
                resolve_clan_tribe,
            )

            generation = members[0].clan_generation if members else None
            resolution = resolve_clan_tribe(
                clan,
                generation,
                [
                    ClanTribeMemberWire(
                        agent_clan=clan,
                        agent_clan_generation=member.clan_generation,
                        clan_tribe=member.clan_tribe,
                        launch_timestamp=member.timestamp,
                        identity=f"{member.artifact_dir}:{member.name}",
                    )
                    for member in members
                ],
            )
            return (resolution.tribe,) if resolution.tribe else ()
        except Exception:
            newest = max(explicit, key=lambda member: member.timestamp)
            return (newest.clan_tribe,) if newest.clan_tribe else ()
    return tuple(dict.fromkeys(member.tribe for member in members if member.tribe))


def _members_label(count: int) -> str:
    return "member" if count == 1 else "members"


__all__ = ["agent_catalog_response"]
