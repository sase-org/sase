"""Research clan completion and canonical research reports."""

from __future__ import annotations

from collections.abc import Sequence
import re
from typing import Any

from sase.agent._host_completion_history import query_history_records
from sase.agent._host_completion_types import (
    HostCompletion,
    ResearchClanStatus,
    ResearchReportRecord,
    optional_str,
    unknown_completion,
)
from sase.agent._host_completion_verdict import verdict_from_records
from sase.agent.names import find_named_agent
from sase.core.artifact_file_query_facade import query_artifact_file_associations
from sase.plan_chain import AGENT_SESSION_SEPARATOR, agent_session_base

_CANONICAL_RESEARCH_LABEL_RE = re.compile(
    r"^research:(?P<ym>\d{6})/(?P<dir>[^/]+)/(?P<stem>[^/]+)\.md$"
)


def lookup_research_report(agent_name: str) -> tuple[ResearchReportRecord, ...]:
    """Return canonical explicit ``research:<YYYYMM>/<name>/<name>.md`` reports owned by *agent_name*."""
    if not isinstance(agent_name, str) or not agent_name.strip():
        return ()
    target = agent_name.strip()
    try:
        named = find_named_agent(target, include_dead=True)
    except Exception:  # noqa: BLE001 - unreadable registry degrades empty.
        return ()
    if named is None or not named.artifacts_dir:
        return ()
    return _research_reports_for_dirs(target, (named.artifacts_dir,))


def lookup_research_clan(clan: str) -> ResearchClanStatus | None:
    """Return fail-closed completion and canonical report state for a research clan."""
    if not isinstance(clan, str) or not clan.strip():
        return None
    clan_name = clan.strip()
    return research_clan_status(
        clan_name, query_history_records([clan_history_filter(clan_name)])
    )


def clan_history_filter(clan_name: str) -> dict[str, Any]:
    return {"kind": "contains", "field": "agent_name", "value": f"{clan_name}."}


def research_clan_status(
    clan_name: str, candidates: Sequence[Any] | None
) -> ResearchClanStatus | None:
    """The state of one clan, from records that may include other agents'."""
    lead_name = f"{clan_name}.final"
    expected_linker_name = f"{clan_name}.linker"
    if candidates is None:
        return ResearchClanStatus(
            clan=clan_name, lead_name=lead_name, lead=unknown_completion()
        )

    clan_records = [
        record
        for record in candidates
        if record.agent_meta is not None
        and isinstance(record.agent_meta.name, str)
        and _belongs_to_clan(record.agent_meta, clan_name=clan_name)
    ]
    if not clan_records:
        return None

    records_by_member: dict[str, list[Any]] = {}
    for record in clan_records:
        member_name = _clan_member_session_name(record.agent_meta, clan_name=clan_name)
        if member_name is None:
            continue
        records_by_member.setdefault(member_name, []).append(record)

    if not records_by_member:
        return ResearchClanStatus(
            clan=clan_name, lead_name=lead_name, lead=unknown_completion()
        )

    lead_records = records_by_member.get(lead_name, [])
    linker_records = records_by_member.get(expected_linker_name, [])
    lead = (
        verdict_from_records(
            lead_records,
            recovery_project=str(lead_records[0].project_name),
        )
        if lead_records
        else None
    )
    linker_name = expected_linker_name if linker_records else None
    linker = (
        verdict_from_records(
            linker_records,
            recovery_project=str(linker_records[0].project_name),
        )
        if linker_records
        else None
    )

    researchers: dict[str, HostCompletion] = {
        member_name: verdict_from_records(member_records)
        for member_name, member_records in sorted(records_by_member.items())
        if member_name not in {lead_name, expected_linker_name}
    }

    canonical_report: ResearchReportRecord | None = None
    publisher_name = (
        linker_name if linker_records else (lead_name if lead_records else None)
    )
    publisher_records = linker_records if linker_records else lead_records
    if publisher_name is not None and publisher_records:
        publisher_dirs = tuple(
            dict.fromkeys(
                str(record.artifact_dir)
                for record in publisher_records
                if getattr(record, "artifact_dir", None)
            )
        )
        reports = _research_reports_for_dirs(publisher_name, publisher_dirs)
        canonical_report = reports[-1] if reports else None

    return ResearchClanStatus(
        clan=clan_name,
        lead_name=lead_name,
        lead=lead,
        linker_name=linker_name,
        linker=linker,
        researchers=researchers,
        canonical_report=canonical_report,
    )


def _belongs_to_clan(meta: Any, *, clan_name: str) -> bool:
    """Whether one record is a member of *clan_name*, not just named under it.

    A swarm shares its bead's name with the epic its planner created, so the
    phases of epic ``X.1`` are also named under clan ``X``. A record that names
    a clan belongs only to that one. An older record without one belongs by name
    when it is a direct member or one of its turns.
    """
    if f"{clan_name}." not in meta.name:
        return False
    recorded = getattr(meta, "agent_clan", None)
    if isinstance(recorded, str) and recorded:
        return recorded == clan_name
    prefix = f"{clan_name}."
    member = _session_base_below_clan(meta.name, clan_name=clan_name) or meta.name
    role = member.removeprefix(prefix)
    return member.startswith(prefix) and "." not in role and not role.isdigit()


def _session_base_below_clan(
    name: str, *, clan_name: str, agent_clan: object = None
) -> str | None:
    """Return the session of the turn *name*, unless that is the clan itself.

    Without a recorded clan, ``<clan>.plan`` reads as an old planner turn of an
    agent called ``<clan>``.
    """
    base = agent_session_base(name, agent_clan=agent_clan)
    return base if base and base != clan_name else None


def _clan_member_session_name(meta: object, *, clan_name: str) -> str | None:
    agent_session = getattr(meta, "agent_session", None)
    if isinstance(agent_session, str) and agent_session.startswith(f"{clan_name}."):
        return agent_session
    name = getattr(meta, "name", None)
    if not isinstance(name, str) or not name:
        return None
    return (
        _session_base_below_clan(
            name, clan_name=clan_name, agent_clan=getattr(meta, "agent_clan", None)
        )
        or name
    )


def _research_reports_for_dirs(
    target_agent: str,
    artifact_dirs: tuple[str, ...],
) -> tuple[ResearchReportRecord, ...]:
    if not artifact_dirs:
        return ()
    results: list[ResearchReportRecord] = []
    seen_ids: set[str] = set()
    for artifact_dir in dict.fromkeys(artifact_dirs):
        try:
            rows, _identity = query_artifact_file_associations(
                agent_artifacts_dir=artifact_dir,
                explicit_only=True,
            )
        except Exception:  # noqa: BLE001 - unreadable index degrades empty.
            continue
        for row in rows:
            if getattr(row, "explicit", False) is not True:
                continue
            row_id = getattr(row, "id", None)
            label = getattr(row, "label", None)
            row_agent = getattr(row, "agent_name", None)
            if not isinstance(row_id, str) or not row_id or row_id in seen_ids:
                continue
            if not _agent_owns_row(row_agent, target_agent):
                continue
            if not _is_canonical_research_label(label):
                continue
            assert isinstance(label, str)
            seen_ids.add(row_id)
            results.append(
                ResearchReportRecord(
                    artifact_id=row_id,
                    ref=_explicit_artifact_ref(row_id),
                    label=label,
                    agent_name=(
                        row_agent if isinstance(row_agent, str) else target_agent
                    ),
                    source_path=optional_str(getattr(row, "source_path", None)),
                )
            )
    return tuple(results)


def _agent_owns_row(row_agent: object, target_agent: str) -> bool:
    if not isinstance(row_agent, str) or not row_agent.strip():
        return False
    owner = row_agent.strip()
    if owner == target_agent:
        return True
    if AGENT_SESSION_SEPARATOR not in owner:
        return False
    return agent_session_base(owner) == target_agent


def _is_canonical_research_label(label: object) -> bool:
    if not isinstance(label, str) or "_assets/" in label:
        return False
    match = _CANONICAL_RESEARCH_LABEL_RE.fullmatch(label)
    if match is None:
        return False
    directory = match.group("dir")
    stem = match.group("stem")
    if directory.endswith("_assets") or "__" in stem:
        return False
    return directory == stem


def _explicit_artifact_ref(artifact_id: str) -> str:
    if artifact_id.startswith("file:explicit:"):
        return artifact_id
    if artifact_id.startswith("explicit:"):
        return f"file:{artifact_id}"
    return f"file:explicit:{artifact_id}"
