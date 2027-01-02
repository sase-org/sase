"""In-memory filtering index for rows in the Artifacts Beads pane."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from types import MappingProxyType

from sase.bead.flag_fields import is_flag_bead
from sase.bead.note_presentation import bead_note_search_text
from sase.bead.plus_one_presentation import plus_one_evidence_search_text
from sase.bead.reopen_presentation import close_history_search_text
from sase.bug_links import normalize_external_ref
from sase.task_types import issue_task_type_slug, task_type_fields_search_text

from .beads_data import BeadsSnapshot, ProjectBead
from .beads_data_models import ExternalIssueLink, StandingAgent
from .beads_list import BeadRowKind, agent_option_id, row_option_id
from .beads_standing import agent_search_text, standing_parent


@dataclass(frozen=True)
class _BeadFilterRecord:
    row_kind: BeadRowKind
    project: str
    project_display_name: str
    project_labels: frozenset[str]
    type_labels: frozenset[str]
    task_type_labels: frozenset[str]
    tier_labels: frozenset[str]
    status_labels: frozenset[str]
    size_labels: frozenset[str]
    due_labels: frozenset[str]
    has_labels: frozenset[str]
    bug_labels: frozenset[str]
    issue_labels: frozenset[str]
    assignee: str
    owner: str
    model: str
    timestamp: int | None
    haystack: tuple[str, ...]
    option_id: str
    bead_id: str
    standing: tuple[str, str] | None = None
    """The standing task whose row, run or agent this is."""

    run_option_id: str = ""
    """The run that an agent worked on."""


@dataclass(frozen=True)
class BeadFilterIndex:
    source_key: tuple[object, ...]
    records: tuple[_BeadFilterRecord, ...]
    by_option_id: Mapping[str, _BeadFilterRecord]

    def __iter__(self) -> Iterator[_BeadFilterRecord]:
        return iter(self.records)

    def __len__(self) -> int:
        return len(self.records)


def beads_filter_source_key(snapshot: BeadsSnapshot) -> tuple[object, ...]:
    """Return the filter-index cache key for one Beads snapshot.

    The key folds the stranded-report token into the snapshot source key so
    ``status:stranded`` rebuilds when stranded reports change instead of
    serving stale rows.
    """
    from sase.ace.tui.models.agent_stranded import stranded_snapshot_token

    return (snapshot.source_key, stranded_snapshot_token(snapshot.projects))


def build_bead_filter_index(snapshot: BeadsSnapshot) -> BeadFilterIndex:
    """Build one prefolded record per bead in the loaded snapshot."""

    # Standing tasks come first, as in the list, so that a limit keeps them.
    standing = [
        ProjectBead(project, group.task)
        for (project, _), group in snapshot.standing.items()
    ]
    records = [
        *(_record(snapshot, "task", item) for item in standing),
        *(
            record
            for item in snapshot.tasks
            if (item.project, item.issue.id) not in snapshot.standing
            for record in _task_records(snapshot, item)
        ),
        *(_record(snapshot, "flag", item) for item in snapshot.flags),
        *(_record(snapshot, "epic", item) for item in snapshot.epics),
        *(
            _record(snapshot, "phase", item)
            for phases in snapshot.phases_by_epic.values()
            for item in phases
        ),
    ]
    frozen_records = tuple(records)
    return BeadFilterIndex(
        source_key=beads_filter_source_key(snapshot),
        records=frozen_records,
        by_option_id=MappingProxyType(
            {record.option_id: record for record in frozen_records}
        ),
    )


def without_implied_agents(
    records: Sequence[_BeadFilterRecord],
) -> tuple[_BeadFilterRecord, ...]:
    """Leave out every agent whose run is among *records*, too.

    An agent is found by everything that finds its run. Only a match on the agent
    alone has to unfold the run.
    """
    found = {record.option_id for record in records}
    return tuple(
        record
        for record in records
        if record.row_kind != "agent" or record.run_option_id not in found
    )


def _task_records(
    snapshot: BeadsSnapshot, item: ProjectBead
) -> Iterator[_BeadFilterRecord]:
    """Yield the record of a task, and of each agent if it is a run."""
    parent = standing_parent(snapshot, item.project, item.issue)
    agents: tuple[StandingAgent, ...] = ()
    if parent is not None:
        agents = snapshot.standing[parent].facts.agents.get(item.issue.id, ())
    if not agents:
        yield _record(snapshot, "task", item)
        return
    # The agents have rows of their own, so the run is not found by their text.
    run = _record(
        snapshot,
        "task",
        ProjectBead(item.project, replace(item.issue, contributions=[])),
    )
    yield run
    for agent in agents:
        yield replace(
            run,
            row_kind="agent",
            model=agent.facts["model"] or run.model,
            haystack=_fold_haystack((*run.haystack, *agent_search_text(agent))),
            option_id=agent_option_id(snapshot, item.project, item.issue.id, agent),
            run_option_id=run.option_id,
        )


def _record(
    snapshot: BeadsSnapshot,
    row_kind: BeadRowKind,
    item: ProjectBead,
) -> _BeadFilterRecord:
    issue = item.issue
    project = item.project
    issue_key = (project, issue.id)
    display_name = snapshot.display_names.get(project, project)
    type_labels = _fold_labels(
        ("flag",) if is_flag_bead(issue) else (issue.issue_type.value,)
    )
    task_type_labels = _fold_labels(
        (issue_task_type_slug(issue.task_type),)
        if issue.issue_type.value == "task"
        else ()
    )
    tier_labels = _fold_labels(() if issue.tier is None else (issue.tier.value,))
    status_labels = set(_fold_labels((issue.status.value,)))
    if issue_key in snapshot.blocked_ids:
        status_labels.add("blocked")
    if issue.is_ready_to_work:
        status_labels.add("launched")
    if issue_key in snapshot.triage_gates:
        status_labels.add("triage")
    from sase.ace.tui.models.agent_stranded import cached_stranded_verdict_state
    from sase.bead.contribution_presentation import contributions_search_text

    if cached_stranded_verdict_state(project, issue.id) == "stranded":
        status_labels.add("stranded")
    size_labels = _fold_labels(() if issue.size is None else (issue.size.value,))
    due = snapshot.flag_due.get(issue_key)
    due_labels = _fold_labels(() if due is None else (due.state,))
    has_labels = set[str]()
    if snapshot.plan_links.get(issue_key):
        has_labels.add("plan")
    external_links = snapshot.external_links.get(issue_key, ())
    if _issue_has_external_ref(issue, project):
        has_labels.add("bug")
    if issue.dependencies:
        has_labels.add("deps")
    if issue.notes_text.strip():
        has_labels.add("notes")
    if issue_key in snapshot.triage_gates:
        has_labels.add("triage")
    if issue.plus_one_count:
        has_labels.add("+1")
    if issue.close_history:
        has_labels.add("reopened")
    project_labels = _fold_labels((project, display_name))
    bug_labels = _bug_labels(external_links)
    issue_labels = _issue_labels(external_links)
    folded_has = frozenset(has_labels)
    folded_statuses = frozenset(status_labels)
    haystack = _fold_haystack(
        (
            issue.id,
            issue.title,
            issue.description,
            task_type_fields_search_text(issue),
            bead_note_search_text(issue.notes),
            issue.design,
            *issue.refs,
            plus_one_evidence_search_text(issue.plus_one_evidence),
            close_history_search_text(issue.close_history),
            contributions_search_text(issue.contributions),
            issue.assignee,
            issue.owner,
            issue.created_by,
            issue.model,
            issue.patch_name,
            issue.patch_bug_id,
            issue.external_ref,
            issue.parent_id or "",
            project,
            display_name,
            *(
                value
                for link in external_links
                for value in (
                    link.external_ref,
                    link.project,
                    link.display_project,
                    link.issue_id,
                    link.state,
                    link.relation,
                    "" if link.issue is None else link.issue.title,
                    "" if link.issue is None else link.issue.body,
                    "" if link.issue is None else link.issue.url,
                    "" if link.issue is None else " ".join(link.issue.labels),
                )
            ),
            *type_labels,
            *task_type_labels,
            *tier_labels,
            *folded_statuses,
            *size_labels,
            *due_labels,
            *folded_has,
            *bug_labels,
            *issue_labels,
        )
    )
    return _BeadFilterRecord(
        row_kind=row_kind,
        project=project,
        project_display_name=display_name,
        project_labels=project_labels,
        type_labels=type_labels,
        task_type_labels=task_type_labels,
        tier_labels=tier_labels,
        status_labels=folded_statuses,
        size_labels=size_labels,
        due_labels=due_labels,
        has_labels=folded_has,
        bug_labels=bug_labels,
        issue_labels=issue_labels,
        assignee=issue.assignee,
        owner=issue.owner,
        model=issue.model,
        timestamp=_timestamp_epoch(issue.updated_at or issue.created_at),
        haystack=haystack,
        option_id=row_option_id(snapshot, row_kind, project, issue.id),
        bead_id=issue.id,
        standing=(
            issue_key
            if issue_key in snapshot.standing
            else standing_parent(snapshot, project, issue)
        ),
    )


def _fold_values(values: tuple[str, ...]) -> frozenset[str]:
    return frozenset(value.casefold() for value in values if value)


def _fold_labels(values: tuple[str, ...]) -> frozenset[str]:
    return _fold_values(values)


def _fold_haystack(values: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(value.casefold() for value in values if value))


def _issue_has_external_ref(issue: object, project: str) -> bool:
    external_ref = normalize_external_ref(
        getattr(issue, "external_ref", ""),
        project=project,
    )
    if external_ref:
        return True
    return any(
        ref.strip().casefold().startswith("bug:")
        and bool(normalize_external_ref(ref, project=project))
        for ref in getattr(issue, "refs", ())
    )


def _bug_labels(links: tuple[ExternalIssueLink, ...]) -> frozenset[str]:
    labels: set[str] = set()
    for link in links:
        labels.update(
            {
                link.external_ref,
                link.issue_id,
                f"#{link.issue_id}",
                link.state,
                link.relation,
                link.project,
                link.display_project,
            }
        )
        if link.stale:
            labels.add("stale")
        if link.drift:
            labels.add("drift")
    if not labels:
        labels.add("none")
    return _fold_labels(tuple(labels))


def _issue_labels(links: tuple[ExternalIssueLink, ...]) -> frozenset[str]:
    labels: set[str] = set()
    for link in links:
        if link.issue is None:
            continue
        labels.update(link.issue.labels)
    return _fold_labels(tuple(labels))


def _timestamp_epoch(value: str) -> int | None:
    raw = value.strip()
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        from sase.core.time import get_timezone

        parsed = parsed.replace(tzinfo=get_timezone())
    return int(parsed.timestamp())


__all__ = [
    "BeadFilterIndex",
    "beads_filter_source_key",
    "build_bead_filter_index",
    "without_implied_agents",
]
