"""Stable plugin API for host-owned agent completion facts."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
import json
from pathlib import Path
import re
import time
from typing import Any, Literal

from sase.agent.names import find_named_agent
from sase.agent.names._lookup_artifacts import projects_root
from sase.core.agent_scan_facade import (
    default_agent_artifact_index_path,
    query_agent_artifact_index,
    scan_agent_artifact_dirs,
)
from sase.core.agent_scan_wire import AgentArtifactIndexQueryWire
from sase.core.agent_scan_wire_conversion import agent_scan_wire_to_json_dict
from sase.core.artifact_file_query_facade import query_artifact_file_associations
from sase.core.rust import require_rust_binding
from sase.plan_chain import AGENT_SESSION_SEPARATOR, agent_session_base

Verdict = Literal[
    "running", "needs_you", "settled", "finalizer_failed", "failed", "unknown"
]
Recovery = Literal["pending", "active", "none", "unknown"]


# symvision: https://github.com/bobs-org/sase-bob.git
@dataclass(frozen=True, slots=True)
class HostCompletion:
    """One immutable host-completion observation for a named agent session."""

    verdict: Verdict
    outcome: str | None = None
    finalizer_status: str | None = None
    commits: tuple[str, ...] = ()
    artifacts: tuple[str, ...] = ()
    host: str | None = None
    model: str | None = None
    launched_at: str | None = None
    ended_at: float | None = None
    latest_turn: str | None = None
    waiting: bool = False
    pending_gate_id: str | None = None
    pending_notification_id: str | None = None
    pending_gate_kind: str | None = None
    recovery: Recovery | None = None


# symvision: https://github.com/bobs-org/sase-bob.git
@dataclass(frozen=True, slots=True)
class ResearchReportRecord:
    """One durable explicit canonical research report owned by an agent."""

    artifact_id: str
    ref: str
    label: str
    agent_name: str
    source_path: str | None = None


# symvision: https://github.com/bobs-org/sase-bob.git
@dataclass(frozen=True, slots=True)
class ResearchClanStatus:
    """Summary completion and canonical-report state for one research clan."""

    clan: str
    lead_name: str
    lead: HostCompletion | None = None
    linker_name: str | None = None
    linker: HostCompletion | None = None
    researchers: dict[str, HostCompletion] = field(default_factory=dict)
    canonical_report: ResearchReportRecord | None = None


_CANONICAL_RESEARCH_LABEL_RE = re.compile(
    r"^research:(?P<ym>\d{6})/(?P<dir>[^/]+)/(?P<stem>[^/]+)\.md$"
)


# symvision: https://github.com/bobs-org/sase-bob.git
def lookup(name: str) -> HostCompletion | None:
    """Return the host verdict for *name*, or ``None`` when it is not present.

    The artifact index provides the full session history. If the name lookup,
    history query, or any relevant artifact record is unreadable or
    incomplete, return an ``unknown`` verdict. In particular, an incomplete
    session history can never produce an optimistic ``settled`` result.
    """

    if not isinstance(name, str) or not name.strip():
        return None
    try:
        named = find_named_agent(name.strip(), include_dead=True)
    except Exception:  # noqa: BLE001 - this public API degrades to unknown.
        return _unknown()
    if named is None:
        return None

    root = projects_root()
    try:
        root_scan = scan_agent_artifact_dirs(root, [named.artifacts_dir])
    except Exception:  # noqa: BLE001 - unreadable host records are unknown.
        return _unknown()
    if (
        root_scan.stats.json_decode_errors
        or root_scan.stats.os_errors
        or len(root_scan.records) != 1
    ):
        return _unknown()

    root_record = root_scan.records[0]
    meta = root_record.agent_meta
    if meta is None:
        return _unknown()
    session_name = (
        meta.agent_session
        or (
            agent_session_base(meta.name, agent_clan=meta.agent_clan)
            if meta.name
            else None
        )
        or meta.name
        or named.name
    )

    query = AgentArtifactIndexQueryWire(
        include_active=True,
        include_recent_completed=True,
        include_full_history=True,
        active_limit=None,
        recent_completed_limit=None,
        include_hidden=True,
        freshness="revalidate",
        candidate_filter={
            "kind": "all",
            "filters": [
                {
                    "kind": "equals",
                    "field": "project",
                    "value": root_record.project_name,
                },
                {
                    "kind": "any",
                    "filters": [
                        {
                            "kind": "equals",
                            "field": "agent_name",
                            "value": session_name,
                        },
                        {
                            "kind": "equals",
                            "field": "agent_session",
                            "value": session_name,
                        },
                        {
                            "kind": "contains",
                            "field": "agent_name",
                            "value": session_name,
                        },
                    ],
                },
            ],
        },
    )
    try:
        session_scan = query_agent_artifact_index(
            default_agent_artifact_index_path(), root, query
        )
    except Exception:  # noqa: BLE001 - do not turn an index failure into success.
        return _unknown()
    if not _snapshot_is_complete(session_scan):
        return _unknown()

    records = [
        record
        for record in session_scan.records
        if record.agent_meta is not None
        and (
            record.agent_meta.name == session_name
            or record.agent_meta.agent_session == session_name
            or (
                record.agent_meta.name is not None
                and agent_session_base(
                    record.agent_meta.name,
                    agent_clan=record.agent_meta.agent_clan,
                )
                == session_name
            )
        )
    ]
    if not any(record.artifact_dir == root_record.artifact_dir for record in records):
        records.append(root_record)
    if not records:
        return _unknown()

    return _verdict_from_records(records, recovery_project=root_record.project_name)


# symvision: https://github.com/bobs-org/sase-bob.git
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


# symvision: https://github.com/bobs-org/sase-bob.git
def lookup_research_clan(clan: str) -> ResearchClanStatus | None:
    """Return fail-closed completion and canonical report state for a research clan."""
    if not isinstance(clan, str) or not clan.strip():
        return None
    clan_name = clan.strip()
    lead_name = f"{clan_name}.final"
    expected_linker_name = f"{clan_name}.linker"

    root = projects_root()
    query = AgentArtifactIndexQueryWire(
        include_active=True,
        include_recent_completed=True,
        include_full_history=True,
        active_limit=None,
        recent_completed_limit=None,
        include_hidden=True,
        freshness="revalidate",
        candidate_filter={
            "kind": "contains",
            "field": "agent_name",
            "value": f"{clan_name}.",
        },
    )
    try:
        clan_scan = query_agent_artifact_index(
            default_agent_artifact_index_path(), root, query
        )
    except Exception:  # noqa: BLE001 - do not turn an index failure into success.
        return ResearchClanStatus(clan=clan_name, lead_name=lead_name, lead=_unknown())

    if not _snapshot_is_complete(clan_scan):
        return ResearchClanStatus(clan=clan_name, lead_name=lead_name, lead=_unknown())

    clan_records = [
        record
        for record in clan_scan.records
        if record.agent_meta is not None
        and (
            record.agent_meta.agent_clan == clan_name
            or (
                isinstance(record.agent_meta.name, str)
                and record.agent_meta.name.startswith(f"{clan_name}.")
            )
        )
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
        return ResearchClanStatus(clan=clan_name, lead_name=lead_name, lead=_unknown())

    lead_records = records_by_member.get(lead_name, [])
    linker_records = records_by_member.get(expected_linker_name, [])
    lead = (
        _verdict_from_records(
            lead_records,
            recovery_project=str(lead_records[0].project_name),
        )
        if lead_records
        else None
    )
    linker_name = expected_linker_name if linker_records else None
    linker = (
        _verdict_from_records(
            linker_records,
            recovery_project=str(linker_records[0].project_name),
        )
        if linker_records
        else None
    )

    researchers: dict[str, HostCompletion] = {
        member_name: _verdict_from_records(member_records)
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


def _clan_member_session_name(meta: object, *, clan_name: str) -> str | None:
    agent_session = getattr(meta, "agent_session", None)
    if isinstance(agent_session, str) and agent_session.startswith(f"{clan_name}."):
        return agent_session
    name = getattr(meta, "name", None)
    if not isinstance(name, str) or not name:
        return None
    agent_clan = getattr(meta, "agent_clan", None)
    base = agent_session_base(name, agent_clan=agent_clan)
    if isinstance(base, str) and base:
        return base
    return name


def _snapshot_is_complete(scan: object) -> bool:
    completeness = getattr(scan, "index_completeness", None)
    stats = getattr(scan, "stats", None)
    if completeness is None or stats is None:
        return False
    return bool(
        completeness.complete_history
        and completeness.source_reconciled
        and not stats.json_decode_errors
        and not stats.os_errors
    )


def _verdict_from_records(
    records: Sequence[Any], *, recovery_project: str | None = None
) -> HostCompletion:
    if not records:
        return _unknown()
    try:
        binding = require_rust_binding("host_completion_verdict")
        payload = binding(
            _rust_compatible_records(agent_scan_wire_to_json_dict(records))
        )
    except Exception:  # noqa: BLE001 - Rust/API skew or unreadable data is unknown.
        return _unknown()
    if not isinstance(payload, dict):
        return _unknown()
    verdict = payload.get("verdict")
    if verdict not in {
        "running",
        "needs_you",
        "settled",
        "finalizer_failed",
        "failed",
        "unknown",
    }:
        return _unknown()
    latest_turn = _optional_str(payload.get("latest_turn"))
    recovery: Recovery | None = None
    if verdict in {"settled", "failed"} and recovery_project is not None:
        try:
            recovery = _recovery_for_latest_turn(
                records,
                latest_turn=latest_turn,
                project=recovery_project,
            )
        except Exception:  # noqa: BLE001 - recovery facts never alter the verdict.
            recovery = "unknown"
    return HostCompletion(
        verdict=verdict,
        outcome=_optional_str(payload.get("outcome")),
        finalizer_status=_optional_str(payload.get("finalizer_status")),
        commits=_string_tuple(payload.get("commits")),
        artifacts=_string_tuple(payload.get("artifacts")),
        host=_optional_str(payload.get("host")),
        model=_optional_str(payload.get("model")),
        launched_at=_optional_str(payload.get("launched_at")),
        ended_at=(
            payload.get("ended_at")
            if isinstance(payload.get("ended_at"), int | float)
            and not isinstance(payload.get("ended_at"), bool)
            else None
        ),
        latest_turn=latest_turn,
        waiting=payload.get("waiting") is True,
        pending_gate_id=(
            _optional_str(payload.get("pending_gate_id"))
            if verdict == "needs_you"
            else None
        ),
        pending_notification_id=(
            _optional_str(payload.get("pending_notification_id"))
            if verdict == "needs_you"
            else None
        ),
        pending_gate_kind=(
            _optional_str(payload.get("pending_gate_kind"))
            if verdict == "needs_you"
            else None
        ),
        recovery=recovery,
    )


def _recovery_for_latest_turn(
    records: Sequence[Any], *, latest_turn: str | None, project: str
) -> Recovery | None:
    if not latest_turn:
        return None
    turn_record = next(
        (
            record
            for record in records
            if getattr(getattr(record, "agent_meta", None), "name", None) == latest_turn
            or getattr(getattr(record, "agent_meta", None), "agent_session", None)
            == latest_turn
        ),
        None,
    )
    if turn_record is None:
        return None
    meta_path = Path(str(turn_record.artifact_dir)) / "agent_meta.json"
    meta_raw = json.loads(meta_path.read_text(encoding="utf-8"))
    if not isinstance(meta_raw, dict):
        raise ValueError("latest turn metadata is not an object")
    bead_id = meta_raw.get("bead_id")
    if not isinstance(bead_id, str) or not bead_id.strip():
        return None

    from sase.agent.escalation_ledger import (
        eligibility_ledger_view,
        strand_rollout_cutoff,
    )
    from sase.agent.escalation_strand_facts import (
        concrete_strand_recovery_decision,
        strand_eligibility,
    )
    from sase.bead.stranded_facts import collect_stranded_work_input
    from sase.config import get_escalation_config
    from sase.core.stranded_work_facade import reduce_stranded_work

    now = time.time()
    report = reduce_stranded_work(
        collect_stranded_work_input(project, now=now, bead_ids=[bead_id.strip()])
    )
    verdict = next(
        (item for item in report.verdicts if item.bead_id == bead_id.strip()),
        None,
    )
    if verdict is None:
        return "none"
    cutoff = strand_rollout_cutoff(project)
    result, facts = strand_eligibility(
        project,
        verdict,
        now=now,
        rollout_cutoff=now if cutoff is None else cutoff,
        ledger=eligibility_ledger_view(),
    )
    if result is None or facts is None:
        return "unknown"
    recovery = result.get("recovery")
    if recovery not in {"pending", "active", "none", "unknown"}:
        return "unknown"
    if recovery == "pending":
        if not get_escalation_config().strand_chop_enabled:
            return "none"
        if concrete_strand_recovery_decision(facts) is None:
            return "none"
    return recovery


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
                    source_path=_optional_str(getattr(row, "source_path", None)),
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


def _rust_compatible_records(payload: object) -> object:
    """Drop Python-only alias duplicates the Rust wire rejects.

    Python dual-writes ``patch_name``/``changespec_name`` and
    ``commit_patch_name``/``commit_changespec_name``; Rust models each pair
    as one field with an alias, so sending both keys is a serde
    duplicate-field error. Keep the canonical Rust field, carrying the alias
    value forward when only it is set.
    """

    if not isinstance(payload, list):
        return payload
    for record in payload:
        if not isinstance(record, dict):
            continue
        meta = record.get("agent_meta")
        if not isinstance(meta, dict):
            continue
        patch = meta.pop("patch_name", None)
        if not meta.get("changespec_name") and isinstance(patch, str) and patch:
            meta["changespec_name"] = patch
        commit_patch = meta.pop("commit_patch_name", None)
        if (
            not meta.get("commit_changespec_name")
            and isinstance(commit_patch, str)
            and commit_patch
        ):
            meta["commit_changespec_name"] = commit_patch
    return payload


def _unknown() -> HostCompletion:
    return HostCompletion(verdict="unknown")


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _string_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item)


__all__ = [
    "HostCompletion",
    "ResearchClanStatus",
    "ResearchReportRecord",
    "Verdict",
    "lookup",
    "lookup_research_clan",
    "lookup_research_report",
]
