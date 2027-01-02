"""Detail for the monitor and gate turns that one selection puts on screen.

The compact list projection leaves out most monitor and gate facts, such as
the reason and the next action. A selected row loads its own full record, but a
session also renders its members. This module extracts the missing facts from
those members' records and keeps them beside the selected row.

Member rows are never written. The Agents list reads some of the same fields:
``monitor_next_action`` alone can turn a failed lane into a running one. Panels
therefore render :func:`turn_display_row`, a temporary copy with the detail
laid over it.

A session that shows a canceled member also needs that member's reason, which
the list leaves out too. :func:`shown_stop_reason` reads it from the same place.
"""

from __future__ import annotations

import weakref
from collections.abc import Iterable, Sequence
from copy import copy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from sase.agent.status_buckets import CANCELED_STATUS
from sase.agent.stopped_done import stopped_done_status

from ._agent_status_agent_session import child_launch_time
from ._projected_record_detail import (
    TURN_DETAILS_ATTR,
    note_projected_detail_retained,
    projected_agent_hydration_was_attempted,
)
from .agent import Agent, AgentType
from .agent_session_members import concrete_agent_session_turn_rows
from .stopped_turn import turn_was_canceled

if TYPE_CHECKING:
    from sase.core.agent_scan_wire import AgentArtifactRecordWire

TurnKind = Literal["monitor", "gate"]

#: ``agent`` asks only for the reason that a canceled agent member was stopped.
_DetailKind = TurnKind | Literal["agent"]

#: ``loading`` and ``unavailable`` both mean that absent facts prove nothing.
TurnDetailState = Literal["loaded", "loading", "unavailable", "remote"]

#: Monitor fields that ``enrich_agent_from_compact_meta`` leaves unset.
MONITOR_DETAIL_FIELDS: tuple[str, ...] = (
    "monitor_command",
    "monitor_cwd",
    "monitor_reason",
    "monitor_next_action",
    "monitor_next_output",
    "monitor_next_model",
    "monitor_completion_ref",
    "monitor_profile",
    "monitor_policy_digest",
    "monitor_timeout_seconds",
    "monitor_idle_timeout_seconds",
    "monitor_output_truncated",
    "monitor_diagnostic_manifest_ref",
    "monitor_retained_log_ref",
    "continuation_monitor_result_id",
    "continuation_monitor_result_ref",
    "continuation_checkpoint_ref",
    "continuation_node_ref",
    "continuation_manifest_ref",
    "monitor_budget_decision_path",
    "monitor_followup_prompt_path",
    "monitor_host_completion_message",
    "monitor_host_completion_reason",
    "stop_reason",
)

#: Gate fields that ``enrich_agent_from_compact_meta`` leaves unset.
GATE_DETAIL_FIELDS: tuple[str, ...] = (
    "gate_output_path",
    "gate_output_truncated",
    "gate_creator_agent",
    "gate_next_action",
    "gate_next_fork",
    "gate_next_output",
    "gate_next_model",
    "gate_followup_prompt_path",
    "gate_elapsed_seconds",
    "gate_reason",
    "gate_timeout_seconds",
    "gate_request_fingerprint",
    "gate_workspace_policy",
    "gate_decision_path",
    "stop_reason",
)

_DISPLAY_STATE_ATTR = "_turn_display_state"


@dataclass(frozen=True, slots=True)
class TurnDetail:
    """Deferred facts of one turn, or the finding that no record has them."""

    values: tuple[tuple[str, Any], ...] = ()
    available: bool = True


TURN_DETAIL_UNAVAILABLE = TurnDetail(available=False)


@dataclass(frozen=True, slots=True)
class TurnDetailRequest:
    """One member whose detail a read must fetch, fixed at request time."""

    member_ref: weakref.ref[Agent] = field(compare=False, repr=False)
    artifact_dir: str
    kind: _DetailKind
    turn_id: str | None
    version: tuple[object, ...]


@dataclass(frozen=True, slots=True)
class _RetainedTurnDetail:
    member_ref: weakref.ref[Agent]
    version: tuple[object, ...]
    detail: TurnDetail


def turn_kind(row: Agent) -> TurnKind | None:
    """Return the turn kind of a member row.

    A starter carries its monitor's id too, so the id alone proves nothing.
    """
    if row.is_monitor:
        return "monitor"
    if row.is_gate:
        return "gate"
    return None


def _turn_id(row: Agent, kind: TurnKind) -> str | None:
    return row.monitor_id if kind == "monitor" else row.gate_id


def _turn_row_version(row: Agent) -> tuple[object, ...]:
    """Snapshot the list facts that identify one generation of a turn row."""
    return (
        row.identity,
        row.index_record_dir,
        row.status,
        row.pid,
        row.process_identity,
        row.stop_time,
        row.monitor_id,
        row.monitor_state,
        row.monitor_exit_code,
        row.monitor_followup_outcome,
        row.monitor_followup_agent,
        row.monitor_followup_error,
        row.monitor_host_completion_status,
        row.gate_id,
        row.gate_state,
        row.gate_followup_outcome,
    )


def _rendered_turn_rows(agent: Agent) -> tuple[Agent, ...]:
    """Return the member rows that *agent*'s panel renders below its header."""
    if agent.is_clan_container:
        return ()
    if agent.is_agent_session_container_row:
        return concrete_agent_session_turn_rows(agent)
    return tuple(agent.followup_agents)


def _canceled_member(agent: Agent) -> Agent | None:
    """Return the member whose cancellation a session row mirrors, if any.

    A row that was itself canceled loads the reason with its own record.
    """
    if (
        agent.status != CANCELED_STATUS
        or agent.stop_settled_status is not None
        or agent.is_clan_container
    ):
        return None
    return max(
        (
            row
            for row in (*agent.followup_agents, *_rendered_turn_rows(agent))
            if turn_was_canceled(row)
        ),
        key=child_launch_time,
        default=None,
    )


def shown_stop_reason(agent: Agent) -> str | None:
    """Return why the turn that *agent* shows was canceled, once it is known."""
    if agent.status != CANCELED_STATUS:
        return None
    if agent.stop_reason:
        return agent.stop_reason
    member = _canceled_member(agent)
    if member is None:
        return None
    if member.stop_reason:
        return member.stop_reason
    detail = _retained_detail(agent, member)
    reason = dict(detail.values).get("stop_reason") if detail is not None else None
    return reason if isinstance(reason, str) else None


def _retained_detail(owner: Agent, member: Agent) -> TurnDetail | None:
    retained = getattr(owner, TURN_DETAILS_ATTR, None)
    if not retained:
        return None
    entry = retained.get(id(member))
    if (
        entry is None
        or entry.member_ref() is not member
        or entry.version != _turn_row_version(member)
    ):
        return None
    detail: TurnDetail = entry.detail
    return detail


def _row_needs_detail(row: Agent) -> bool:
    """Return whether *row* is a local compact row with a record to read."""
    return (
        row.record_shape == "list"
        and bool(row.index_record_dir)
        and not row.fleet_origin_alias
        and not getattr(row, "_archive_read_only", False)
    )


def turn_detail_requests(
    owner: Agent, rows: Iterable[Agent] | None = None
) -> tuple[TurnDetailRequest, ...]:
    """Return a request for each rendered turn whose detail *owner* lacks."""
    requests: list[TurnDetailRequest] = []
    for row in _rendered_turn_rows(owner) if rows is None else rows:
        kind = turn_kind(row)
        if kind is None or not _row_needs_detail(row):
            continue
        if _retained_detail(owner, row) is not None:
            continue
        requests.append(
            TurnDetailRequest(
                member_ref=weakref.ref(row),
                artifact_dir=str(row.index_record_dir),
                kind=kind,
                turn_id=_turn_id(row, kind),
                version=_turn_row_version(row),
            )
        )
    member = _canceled_member(owner) if rows is None else None
    if (
        member is not None
        and turn_kind(member) is None
        and not shown_stop_reason(owner)
        and _row_needs_detail(member)
        and _retained_detail(owner, member) is None
    ):
        requests.append(
            TurnDetailRequest(
                member_ref=weakref.ref(member),
                artifact_dir=str(member.index_record_dir),
                kind="agent",
                turn_id=None,
                version=_turn_row_version(member),
            )
        )
    return tuple(requests)


def extract_turn_detail(
    record: AgentArtifactRecordWire | None,
    *,
    kind: _DetailKind,
    turn_id: str | None,
) -> TurnDetail:
    """Return the deferred facts of one turn from its full record.

    Runs on a worker. A record without the matching turn cannot prove that a
    fact was never recorded, so it yields no detail at all.
    """
    from ._loaders._meta_enrichment_gate import apply_gate_done, apply_gate_meta
    from ._loaders._meta_enrichment_monitor import (
        apply_monitor_done,
        apply_monitor_meta,
    )
    from ._loaders._turn_wire_fields import (
        gate_done_fields,
        gate_meta_fields,
        monitor_done_fields,
        monitor_meta_fields,
    )

    if kind == "agent":
        if record is None or record.done is None:
            return TURN_DETAIL_UNAVAILABLE
        return TurnDetail((("stop_reason", record.done.stop_reason),))

    meta = record.agent_meta if record is not None else None
    turn = meta.agent_session_turn if meta is not None else None
    if (
        record is None
        or meta is None
        or turn is None
        or turn.kind != kind
        or not turn.id
        or (turn_id and turn.id != turn_id)
    ):
        return TURN_DETAIL_UNAVAILABLE

    # The helpers write onto a row. A blank one shares nothing with the
    # roster, and leaving the member flag off skips their status reads.
    scratch = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="",
        project_file="",
        status="",
        start_time=None,
    )
    done = record.done
    if done is not None and stopped_done_status(done) is not None:
        scratch.stop_reason = done.stop_reason
    if kind == "monitor":
        apply_monitor_meta(scratch, **monitor_meta_fields(meta), monitor_member=False)
        if done is not None and done.outcome == "monitored":
            apply_monitor_done(scratch, **monitor_done_fields(done))
        names = MONITOR_DETAIL_FIELDS
    else:
        apply_gate_meta(scratch, **gate_meta_fields(meta), gate_member=False)
        if done is not None and done.outcome == "gated":
            apply_gate_done(scratch, **gate_done_fields(done))
        names = GATE_DETAIL_FIELDS
    return TurnDetail(tuple((name, getattr(scratch, name)) for name in names))


def retain_turn_details(
    owner: Agent,
    results: Sequence[tuple[TurnDetailRequest, TurnDetail]],
) -> bool:
    """Keep *results* beside *owner* for the turns that have not changed.

    Returns whether anything was kept. Each result must still match the same
    member object, in the same generation, among the rows *owner* renders now.
    """
    current = {id(row): row for row in (owner, *_rendered_turn_rows(owner))}
    canceled = _canceled_member(owner)
    if canceled is not None:
        current[id(canceled)] = canceled
    retained = {
        key: entry
        for key, entry in (getattr(owner, TURN_DETAILS_ATTR, None) or {}).items()
        if key in current and entry.member_ref() is current[key]
    }
    changed = False
    for request, detail in results:
        member = request.member_ref()
        if (
            member is None
            or current.get(id(member)) is not member
            or _turn_row_version(member) != request.version
        ):
            continue
        retained[id(member)] = _RetainedTurnDetail(
            request.member_ref, request.version, detail
        )
        changed = True
    if changed:
        setattr(owner, TURN_DETAILS_ATTR, retained)
        note_projected_detail_retained(owner)
    return changed


def retain_own_turn_detail(row: Agent, record: AgentArtifactRecordWire) -> None:
    """Keep a directly selected turn's detail beside its own list facts."""
    kind = turn_kind(row)
    if kind is None:
        return
    turn_id = _turn_id(row, kind)
    request = TurnDetailRequest(
        member_ref=weakref.ref(row),
        artifact_dir=str(row.index_record_dir),
        kind=kind,
        turn_id=turn_id,
        version=_turn_row_version(row),
    )
    detail = extract_turn_detail(record, kind=kind, turn_id=turn_id)
    retain_turn_details(row, [(request, detail)])


def turn_display_copy(member: Agent, detail: TurnDetail) -> Agent:
    """Return a temporary copy of *member* with *detail* laid over it."""
    shown = copy(member)
    vars(shown).pop(TURN_DETAILS_ATTR, None)
    if detail.available:
        for name, value in detail.values:
            setattr(shown, name, value)
    setattr(shown, _DISPLAY_STATE_ATTR, "loaded" if detail.available else "unavailable")
    return shown


def turn_display_row(owner: Agent, member: Agent) -> Agent:
    """Return *member* as a panel for *owner* should show it.

    A member that is also selected on its own carries its own detail, which
    outlives the owner's. Rows without separate detail are returned unchanged.
    """
    if turn_kind(member) is None:
        return member
    detail = _retained_detail(member, member) or _retained_detail(owner, member)
    return member if detail is None else turn_display_copy(member, detail)


def turn_detail_state(row: Agent) -> TurnDetailState:
    """Return how far *row*'s absent detail can be trusted to mean "none"."""
    shown: TurnDetailState | None = getattr(row, _DISPLAY_STATE_ATTR, None)
    if shown is not None:
        return shown
    if row.fleet_origin_alias:
        return "remote"
    if row.record_shape == "full":
        # A bare workspace claim is full-shaped but never had a record.
        claim_only = row.from_running_claim and turn_kind(row) and not row.monitor_id
        return "unavailable" if claim_only else "loaded"
    if not row.index_record_dir or projected_agent_hydration_was_attempted(row):
        return "unavailable"
    return "loading"


def turn_detail_signature(agent: Agent) -> tuple[object, ...]:
    """Return every retained fact that can change *agent*'s rendered turns."""
    rows = _rendered_turn_rows(agent)
    if turn_kind(agent) is not None:
        rows = (agent, *rows)
    signature: list[object] = []
    for row in rows:
        if turn_kind(row) is None:
            continue
        detail = _retained_detail(row, row) or _retained_detail(agent, row)
        signature.append(
            (
                row.identity,
                turn_detail_state(turn_display_row(agent, row)),
                detail.values if detail is not None else None,
            )
        )
    if stop_reason := shown_stop_reason(agent):
        signature.append(("stop_reason", stop_reason))
    return tuple(signature)


__all__ = [
    "GATE_DETAIL_FIELDS",
    "MONITOR_DETAIL_FIELDS",
    "TURN_DETAIL_UNAVAILABLE",
    "TurnDetail",
    "TurnDetailRequest",
    "TurnDetailState",
    "extract_turn_detail",
    "retain_own_turn_detail",
    "retain_turn_details",
    "shown_stop_reason",
    "turn_detail_requests",
    "turn_detail_signature",
    "turn_detail_state",
    "turn_display_copy",
    "turn_display_row",
    "turn_kind",
]
