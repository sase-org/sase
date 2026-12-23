"""Pure, in-memory presentation snapshots for Agents-tab tribe panels."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from sase.agent.status_buckets import (
    agent_group_status,
    agent_status_bucket,
    aggregate_agent_group_bucket,
)
from ._agent_clan import (
    sase_agent_status_counts,
    agent_status_projections,
    agent_summary_status_counts,
    clan_members,
)
from ._agent_clan_sections import (
    ClanErrorEntry,
    ClanMemberDigest,
    ClanVariableEntry,
    aggregate_agent_errors,
    aggregate_agent_output_variables,
    aggregate_agent_workflow_variables,
    build_agent_member_digest,
    clan_section_member_rows,
    first_meaningful_line,
)
from ._agent_tree import (
    agent_is_tree_child,
    presentation_anchor_lookup,
    tree_parent_lookup,
)
from .agent import Agent, AgentType, compute_row_runtime
from .agent_session_members import (
    agent_session_running_monitor_row,
    concrete_agent_session_member_rows,
    is_sequential_agent_session_container,
    row_is_monitoring,
)
from .agent_nodes import is_agents_tab_agent_node
from .agent_panels import PanelKey, agent_panel_label
from . import agent_time

if TYPE_CHECKING:
    from ._agent_clan_waves import ClanWaveSummary


type AgentIdentity = tuple[AgentType, str, str | None]
type TribePanelIdentity = tuple[Literal["panel"], PanelKey]


@dataclass(frozen=True, slots=True)
class AgentPanelFocus:
    """Identity and rendered state of the whole panel that owns focus."""

    panel_key: PanelKey
    collapsed: bool

    @property
    def container_identity(self) -> TribePanelIdentity:
        """Return the roster registry identity for this tribe panel."""
        return _tribe_panel_identity(self.panel_key)


@dataclass(frozen=True, slots=True)
class CollapsedAgentPanelFocus(AgentPanelFocus):
    """Compatibility focus value for callers limited to collapsed panels."""

    collapsed: bool = True


@dataclass(frozen=True, slots=True)
class TribeStatusCounts:
    """Status-count projection shared by tribe headers and unit chips."""

    stopped: int = 0
    running: int = 0
    monitoring: int = 0
    queued: int = 0
    waiting: int = 0
    failed: int = 0
    unread: int = 0
    done: int = 0


@dataclass(frozen=True, slots=True)
class _TribeUnitChild:
    """One unnumbered real row nested beneath a tribe roster unit."""

    identity: AgentIdentity
    label: str
    kind: str
    status: str
    effective_bucket: str | None
    model: str
    duration: str
    digest: ClanMemberDigest
    is_marked: bool
    is_unread: bool


@dataclass(frozen=True, slots=True)
class _TribeUnitSnapshot:
    """Immutable roster data for one top-level rendered tribe unit."""

    identity: AgentIdentity
    presented_name: str
    label: str
    kind: str
    status: str
    status_bucket: str
    model: str
    duration: str
    status_counts: TribeStatusCounts | None
    digest: ClanMemberDigest | None
    children: tuple[_TribeUnitChild, ...]
    is_marked: bool
    is_unread: bool
    tab_chip: tuple[str, str] | None = None
    clan_waves: ClanWaveSummary | None = None


@dataclass(frozen=True, slots=True)
class TribeAttentionEntry:
    """A bounded operational triage row for one unit needing attention."""

    unit_identity: AgentIdentity
    unit_label: str
    status: str
    status_bucket: str
    preview: str


@dataclass(frozen=True, slots=True)
class TribeEntryTarget:
    """The roster destination the panel-entry key selects."""

    unit_identity: AgentIdentity | None
    label: str
    kind: Literal["unit", "member", "group"]
    key_label: str = "l"


@dataclass(frozen=True, slots=True)
class AgentTribeSummarySnapshot:
    """Complete renderer-facing snapshot for one tribe metadata document."""

    panel_key: PanelKey
    container_identity: TribePanelIdentity
    label: str
    panel_collapsed: bool
    status: str
    status_bucket: str
    counts: TribeStatusCounts
    clan_count: int
    session_count: int
    lane_count: int
    nested_count: int
    runtime_span: str
    units: tuple[_TribeUnitSnapshot, ...]
    attention: tuple[TribeAttentionEntry, ...]
    errors: tuple[ClanErrorEntry, ...]
    output_variables: tuple[ClanVariableEntry, ...]
    workflow_variables: tuple[ClanVariableEntry, ...]
    entry_target: TribeEntryTarget | None = None
    description: str = ""


def _tribe_panel_identity(panel_key: PanelKey) -> TribePanelIdentity:
    """Return a stable, hashable container identity for a tribe panel."""
    return ("panel", panel_key)


def _panel_label(panel_key: PanelKey) -> str:
    from .tribe_display import tribe_display_for

    label = agent_panel_label(panel_key)
    icon = tribe_display_for(panel_key).icon
    return f"{icon} {label}" if icon else label


def _panel_description(panel_key: PanelKey) -> str:
    from .tribe_display import tribe_display_for

    return tribe_display_for(panel_key).description


def _row_name(agent: Agent) -> str:
    return (
        agent.presented_agent_name
        or agent.agent_name
        or agent.step_name
        or agent.display_name
    )


def _unit_kind(agent: Agent) -> str:
    if agent.is_clan_container:
        return "clan"
    if is_sequential_agent_session_container(agent):
        return "session"
    if agent.agent_type == AgentType.WORKFLOW and not agent.is_workflow_child:
        return "workflow"
    return "agent"


def _member_kind(agent: Agent) -> str:
    if agent.is_agent_session_container_row:
        return "session"
    if agent.is_monitor:
        return "monitor"
    if agent.is_gate:
        return "gate"
    if agent.is_workflow_step_child or agent.agent_type == AgentType.WORKFLOW:
        return "step"
    return "agent"


def _descendant_rows(agent: Agent) -> tuple[Agent, ...]:
    rows: list[Agent] = []
    seen: set[AgentIdentity] = set()
    # Explicit stack, children pushed reversed so they pop in link order: a
    # self-recursive local function would close a cell cycle that pins every
    # visited row until the cyclic collector runs.
    pending = list(reversed((*agent.runtime_children, *agent.followup_agents)))
    while pending:
        row = pending.pop()
        if row.is_clan_container or row.identity in seen:
            continue
        seen.add(row.identity)
        rows.append(row)
        pending.extend(reversed((*row.runtime_children, *row.followup_agents)))
    return tuple(rows)


def tribe_unit_real_rows(unit: Agent) -> tuple[Agent, ...]:
    """Return the real rows represented by one top-level tribe unit."""
    if unit.is_clan_container:
        return clan_section_member_rows(unit)
    if is_sequential_agent_session_container(unit):
        return concrete_agent_session_member_rows(unit)
    return _dedupe_rows((unit, *_descendant_rows(unit)))


def tribe_unit_roots(agents: Sequence[Agent]) -> tuple[Agent, ...]:
    """Return top-level tribe units in their panel presentation order."""
    return tuple(agent for agent in agents if not agent_is_tree_child(agent))


def _dedupe_rows(rows: Sequence[Agent]) -> tuple[Agent, ...]:
    ordered: list[Agent] = []
    seen: set[AgentIdentity] = set()
    for row in rows:
        if row.identity in seen:
            continue
        seen.add(row.identity)
        ordered.append(row)
    return tuple(ordered)


def _relative_child_label(unit: Agent, child: Agent) -> str:
    name = _row_name(child)
    if unit.is_clan_container:
        clan_name = unit.presented_clan_reference_name() or unit.display_name
        prefix = f"{clan_name}."
        if name.startswith(prefix):
            return name[len(prefix) - 1 :]
    agent_session_name = unit.presented_agent_session_reference_name()
    if (
        agent_session_name
        and name.startswith(agent_session_name)
        and len(name) > len(agent_session_name)
    ):
        return name[len(agent_session_name) :]
    return name


def tribe_entry_target_for_row(
    agents: Sequence[Agent],
    row: Agent,
    *,
    key_label: str = "l",
) -> TribeEntryTarget:
    """Resolve one selectable row to its owning tribe roster unit."""
    panel_rows = list(agents)
    parent_lookup = tree_parent_lookup(panel_rows)
    anchor = presentation_anchor_lookup(panel_rows, parent_lookup).get(id(row))
    roots = tribe_unit_roots(panel_rows)
    root_ids = {id(root) for root in roots}

    if anchor is None or id(anchor) not in root_ids:
        return TribeEntryTarget(
            unit_identity=None,
            label=_row_name(row),
            kind="member" if agent_is_tree_child(row) else "unit",
            key_label=key_label,
        )
    if anchor is row:
        return TribeEntryTarget(
            unit_identity=anchor.identity,
            label=_row_name(anchor),
            kind="unit",
            key_label=key_label,
        )
    return TribeEntryTarget(
        unit_identity=anchor.identity,
        label=f"{_row_name(anchor)} › {_relative_child_label(anchor, row)}",
        kind="member",
        key_label=key_label,
    )


def tribe_entry_target_for_group(
    label: str,
    *,
    key_label: str = "l",
) -> TribeEntryTarget:
    """Build the entry target for a collapsed grouping banner."""
    return TribeEntryTarget(
        unit_identity=None,
        label=f"{label} (group)",
        kind="group",
        key_label=key_label,
    )


def _duration(agent: Agent, *, now: datetime) -> str:
    _timestamp, elapsed = compute_row_runtime(agent, now=now)
    return elapsed or "—"


def _model_label(rows: Sequence[Agent]) -> str:
    models = tuple(dict.fromkeys(row.model for row in rows if row.model))
    if not models:
        return "default"
    if len(models) == 1:
        return models[0]
    return "mixed"


def _status_counts(
    rows: Sequence[Agent],
    unread_ids: Collection[AgentIdentity],
) -> TribeStatusCounts:
    counts = agent_summary_status_counts(rows, unread_ids)
    return TribeStatusCounts(
        stopped=counts.stopped,
        running=counts.running,
        monitoring=counts.monitoring,
        queued=counts.queued,
        waiting=counts.waiting,
        failed=counts.failed,
        unread=counts.unread,
        done=counts.done,
    )


def _lane_status_counts(
    rows: Sequence[Agent],
    unread_ids: Collection[AgentIdentity],
) -> tuple[TribeStatusCounts, int]:
    counts = sase_agent_status_counts(rows, unread_ids)
    return (
        TribeStatusCounts(
            stopped=counts.stopped,
            running=counts.running,
            monitoring=counts.monitoring,
            queued=counts.queued,
            waiting=counts.waiting,
            failed=counts.failed,
            unread=counts.unread,
            done=counts.done,
        ),
        counts.total,
    )


def _unit_snapshot(
    unit: Agent,
    *,
    unread_ids: Collection[AgentIdentity],
    marked_ids: Collection[AgentIdentity],
    now: datetime,
    tab_chip: tuple[str, str] | None = None,
) -> _TribeUnitSnapshot:
    rows = tribe_unit_real_rows(unit)
    nested_rows = tuple(row for row in rows if row.identity != unit.identity)
    unit_is_agent_session = is_sequential_agent_session_container(unit)
    effective_bucket_by_identity = {
        projection.agent.identity: projection.bucket
        for projection in agent_status_projections((unit,))
    }
    if unit.is_clan_container:
        base_entries = tuple(
            (member.status, bucket, row_is_monitoring(member, bucket))
            for member in clan_members(unit)
            for bucket in (agent_status_bucket(member),)
        )
    else:
        base_entries = tuple(
            (row.status, bucket, row_is_monitoring(row, bucket))
            for row in rows
            if (bucket := effective_bucket_by_identity.get(row.identity)) is not None
        )
    lanes = clan_members(unit) if unit.is_clan_container else (unit,)
    monitor_entries = tuple(
        (monitor.status, "Running", row_is_monitoring(monitor, "Running"))
        for lane in lanes
        if (monitor := agent_session_running_monitor_row(lane)) is not None
    )
    unit_bucket = (
        agent_status_bucket(unit)
        if unit_is_agent_session
        else aggregate_agent_group_bucket((*base_entries, *monitor_entries))
        or agent_status_bucket(unit)
    )
    children = tuple(
        _TribeUnitChild(
            identity=row.identity,
            label=_relative_child_label(unit, row),
            kind=_member_kind(row),
            status=row.display_status,
            effective_bucket=effective_bucket_by_identity.get(row.identity),
            model=row.model or "default",
            duration=_duration(row, now=now),
            digest=build_agent_member_digest(
                row,
                label=_relative_child_label(unit, row),
                agent_session_depth=1,
            ),
            is_marked=row.identity in marked_ids,
            is_unread=(
                row.identity in unread_ids
                and is_agents_tab_agent_node(row)
                and not unit_is_agent_session
            ),
        )
        for row in nested_rows
    )
    root_digest = None
    if not unit.is_clan_container:
        root_digest = build_agent_member_digest(
            unit,
            label=_row_name(unit),
            agent_session_depth=0,
        )
    return _TribeUnitSnapshot(
        identity=unit.identity,
        presented_name=_row_name(unit),
        label=_row_name(unit),
        kind=_unit_kind(unit),
        status=unit.display_status,
        status_bucket=unit_bucket,
        model=_model_label(rows or (unit,)),
        duration=_duration(unit, now=now),
        status_counts=(
            _status_counts((unit,), unread_ids) if unit.is_clan_container else None
        ),
        digest=root_digest,
        children=children,
        is_marked=any(row.identity in marked_ids for row in rows)
        or (unit.identity in marked_ids),
        is_unread=unit.identity in unread_ids,
        tab_chip=tab_chip,
        clan_waves=unit.clan_waves if unit.is_clan_container else None,
    )


def _attention_preview(
    rows: Sequence[Agent],
    status: str,
    *,
    focus: object | None = None,
) -> str:
    if focus is not None:
        from .failure_focus import (
            failure_cause_summary,
            failure_has_structured_causes,
        )

        try:
            if failure_has_structured_causes(focus):  # type: ignore[arg-type]
                return failure_cause_summary(focus)  # type: ignore[arg-type]
        except Exception:
            pass
    for row in rows:
        preview = first_meaningful_line(row.error_message or row.activity or "")
        if preview:
            return preview
    for row in rows:
        if row.waiting_for:
            from sase.core.agent_scan_wire_markers_wait_turn import format_wait_targets

            return "waiting for " + format_wait_targets(
                row.waiting_for, getattr(row, "wait_turn_bindings", None)
            )
        if row.waiting_for_beads:
            return "waiting for beads " + ", ".join(row.waiting_for_beads)
        if row.waiting_for_hoods:
            return "waiting for hoods " + ", ".join(row.waiting_for_hoods)
    return status


def _runtime_span(rows: Sequence[Agent], *, now: datetime) -> str:
    starts: list[datetime] = []
    for row in rows:
        start = row.run_start_time or row.start_time
        if start is not None:
            starts.append(start)
    if not starts:
        return "—"
    ends = [row.stop_time or now for row in rows if row.start_time is not None]
    if not ends:
        return "—"
    return agent_time.format_compact_duration((max(ends) - min(starts)).total_seconds())


def build_agent_tribe_summary_snapshot(
    panel_key: PanelKey,
    agents: Sequence[Agent],
    *,
    panel_collapsed: bool,
    unread_ids: Collection[AgentIdentity] = (),
    marked_ids: Collection[AgentIdentity] = (),
    now: datetime | None = None,
    entry_target: TribeEntryTarget | None = None,
    tab_chips: Mapping[AgentIdentity, tuple[str, str]] | None = None,
) -> AgentTribeSummarySnapshot:
    """Build a fold-independent tribe snapshot using loaded rows only."""
    reference = now or agent_time.local_now()
    roots = tribe_unit_roots(agents)
    chips = tab_chips or {}
    units = tuple(
        _unit_snapshot(
            agent,
            unread_ids=unread_ids,
            marked_ids=marked_ids,
            now=reference,
            tab_chip=chips.get(agent.identity),
        )
        for agent in roots
    )
    real_rows = _dedupe_rows(
        tuple(row for root in roots for row in tribe_unit_real_rows(root))
    )
    labels = {row.identity: _row_name(row) for row in real_rows}
    attention = tuple(
        TribeAttentionEntry(
            unit_identity=unit.identity,
            unit_label=unit.label,
            status=unit.status,
            status_bucket=unit.status_bucket,
            preview=_attention_preview(
                tribe_unit_real_rows(root) or (root,),
                unit.status,
                focus=getattr(root, "failure_focus", None),
            ),
        )
        for root, unit in zip(roots, units, strict=True)
        if unit.status_bucket in {"Failed", "Stopped", "Waiting"}
    )
    group = agent_group_status(
        (
            unit.status,
            unit.status_bucket,
            row_is_monitoring(root, unit.status_bucket),
        )
        for root, unit in zip(roots, units, strict=True)
    )
    status = group.status or "EMPTY"
    status_bucket = group.bucket or "Running"
    agent_session_identities = {
        row.identity for row in real_rows if is_sequential_agent_session_container(row)
    }
    agent_session_identities.update(
        unit.identity for unit in units if unit.kind == "session"
    )
    nested_count = sum(
        len(agent_status_projections((root,)))
        if root.is_clan_container
        else sum(
            projection.agent.identity != root.identity
            for projection in agent_status_projections((root,))
        )
        if is_sequential_agent_session_container(root)
        else 0
        for root in roots
    )
    lane_counts, lane_count = _lane_status_counts(roots, unread_ids)
    description = _panel_description(panel_key)
    return AgentTribeSummarySnapshot(
        panel_key=panel_key,
        container_identity=_tribe_panel_identity(panel_key),
        label=_panel_label(panel_key),
        panel_collapsed=panel_collapsed,
        status=status,
        status_bucket=status_bucket,
        counts=lane_counts,
        clan_count=sum(unit.kind == "clan" for unit in units),
        session_count=len(agent_session_identities),
        lane_count=lane_count,
        nested_count=nested_count,
        runtime_span=_runtime_span(real_rows, now=reference),
        units=units,
        attention=attention,
        errors=aggregate_agent_errors(real_rows, labels=labels),
        output_variables=aggregate_agent_output_variables(real_rows, labels=labels),
        workflow_variables=aggregate_agent_workflow_variables(
            real_rows,
            labels=labels,
        ),
        entry_target=entry_target,
        description=description,
    )


__all__ = [
    "AgentPanelFocus",
    "AgentTribeSummarySnapshot",
    "CollapsedAgentPanelFocus",
    "TribeAttentionEntry",
    "TribeEntryTarget",
    "TribePanelIdentity",
    "TribeStatusCounts",
    "build_agent_tribe_summary_snapshot",
    "tribe_entry_target_for_group",
    "tribe_entry_target_for_row",
    "tribe_unit_real_rows",
    "tribe_unit_roots",
]
