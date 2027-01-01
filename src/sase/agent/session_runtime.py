"""Working time of the whole agent session that owns one finishing turn.

This module only gathers inputs: it picks each turn's start and end by the
Agents-tab row rules and leaves the interval arithmetic to sase-core.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
import json
from pathlib import Path

from sase.core.agent_runtime_wire import ClanRuntimeMemberWire
from sase.core.agent_scan_wire import AgentArtifactRecordWire
from sase.core.time import get_timezone
from sase.plan_chain import PLAN_CHAIN_PLAN_SUFFIX, canonical_plan_chain_suffix


def agent_session_runtime_seconds(
    artifacts_dir: str | Path,
    *,
    run_started_at: str | None,
    completion_time: datetime,
) -> float | None:
    """Return how long the session of the turn in *artifacts_dir* has worked.

    Agent and monitor turns count, gate turns and the time between turns do
    not, and overlapping turns count once. The finishing turn ends at
    *completion_time*. ``None`` means the total cannot be worked out: the
    session is not indexed with this turn yet, or a turn could not be read.
    """
    # Imported here so runner startup does not pay for the lookup modules.
    from sase.agent.names import find_agent_session_by_member_artifact_dir
    from sase.core.agent_artifact_group_lookup import (
        AgentArtifactGroupLookupUnavailable,
    )
    from sase.core.agent_runtime_facade import aggregate_clan_runtime
    from sase.core.agent_scan_facade import scan_agent_artifact_dirs
    from sase.core.agent_scan_wire import AgentArtifactScanOptionsWire
    from sase.core.paths import sase_projects_dir
    from sase.gate_turn.models import is_gate_turn_member_record

    try:
        found = find_agent_session_by_member_artifact_dir(artifacts_dir)
    except AgentArtifactGroupLookupUnavailable:
        return None
    if found is None:
        return None
    session, finishing = found

    # Read the markers themselves: indexed rows can predate the stop time.
    scan = scan_agent_artifact_dirs(
        sase_projects_dir(),
        [member.artifacts_dir for member in session.members],
        AgentArtifactScanOptionsWire(
            include_prompt_step_markers=False,
            include_raw_prompt_snippets=False,
        ),
    )
    records = {_resolved(record.artifact_dir): record for record in scan.records}
    if completion_time.tzinfo is None:
        completion_time = completion_time.replace(tzinfo=get_timezone())
    finishing_dir = _resolved(finishing.artifacts_dir)
    launches = [member.timestamp for member in session.members]

    turns: list[ClanRuntimeMemberWire] = []
    for member in session.members:
        member_dir = _resolved(member.artifacts_dir)
        record = records.get(member_dir)
        if record is None or record.agent_meta is None:
            return None
        if is_gate_turn_member_record(record):
            continue
        if member_dir == finishing_dir:
            turns.append(
                _finishing_turn(
                    record,
                    run_started_at=run_started_at,
                    completion_time=completion_time,
                )
            )
            continue
        turn = _earlier_turn(record, launches=launches)
        if turn is not None:
            turns.append(turn)
    return aggregate_clan_runtime(turns, now=completion_time).wall_clock_seconds


def _finishing_turn(
    record: AgentArtifactRecordWire,
    *,
    run_started_at: str | None,
    completion_time: datetime,
) -> ClanRuntimeMemberWire:
    wire = _member_wire(record)
    return replace(
        wire,
        run_started_at=wire.run_started_at or run_started_at or _launch_time(record),
        stopped_at=completion_time.isoformat(),
        finished_at=None,
        terminal_is_synthesized=False,
    )


def _earlier_turn(
    record: AgentArtifactRecordWire,
    *,
    launches: Sequence[str],
) -> ClanRuntimeMemberWire | None:
    """Return one earlier turn's interval inputs, or ``None`` to leave it out."""
    wire = _member_wire(record)
    start_text = wire.run_started_at or _launch_time(record)
    continued = any(launch > record.timestamp for launch in launches)
    end = _row_end(record, start=_parse(start_text), continued=continued)
    end = end or wire.stopped_at
    if end is not None:
        # Core takes the earlier of the two ends, so drop the done marker's.
        return replace(
            wire, run_started_at=start_text, stopped_at=end, finished_at=None
        )
    if wire.has_done_marker:
        return replace(wire, run_started_at=start_text)
    if wire.run_started_at and _runner_is_alive(record):
        return wire
    return None


def _row_end(
    record: AgentArtifactRecordWire,
    *,
    start: datetime | None,
    continued: bool,
) -> str | None:
    """Return where the Agents tab ends a turn that stopped working early.

    Mirrors ``row_runtime_terminal_time``. ``None`` means the turn ends at its
    recorded stop, if it has one.
    """
    meta = record.agent_meta
    assert meta is not None
    plans = _own_times(meta.plan_submitted_at, start)
    if plans:
        if meta.plan_approved:
            return max(plans).isoformat()
        feedback = _own_times(meta.feedback_submitted_at, start)
        if feedback:
            resolved = [plan for plan in plans if plan <= max(feedback)]
            if resolved:
                return max(resolved).isoformat()
        is_planner = (
            canonical_plan_chain_suffix(meta.role_suffix) == PLAN_CHAIN_PLAN_SUFFIX
        )
        if is_planner and (meta.stopped_at or record.has_done_marker):
            return max(plans).isoformat()
    questions = _own_times(meta.questions_submitted_at, start)
    if questions and meta.question_response_path and continued:
        return max(questions).isoformat()
    return None


def _member_wire(record: AgentArtifactRecordWire) -> ClanRuntimeMemberWire:
    """Mirror ``ClanRuntimeMemberWire::from_record`` in sase-core."""
    meta = record.agent_meta
    assert meta is not None
    done = record.done
    question = record.pending_question
    return ClanRuntimeMemberWire(
        run_started_at=meta.run_started_at,
        stopped_at=meta.stopped_at,
        finished_at=done.finished_at if done is not None else None,
        has_done_marker=record.has_done_marker,
        terminal_is_synthesized=done is not None and done.outcome == "abandoned",
        plan_submitted_at=list(meta.plan_submitted_at),
        feedback_submitted_at=list(meta.feedback_submitted_at),
        plan_approved=meta.plan_approved,
        questions_submitted_at=list(meta.questions_submitted_at),
        question_response_path=meta.question_response_path,
        pending_question_submitted_at=(
            question.submitted_at if question is not None else None
        ),
    )


def _runner_is_alive(record: AgentArtifactRecordWire) -> bool:
    from sase.agent.names import is_process_alive

    artifact_dir = Path(record.artifact_dir)
    try:
        meta = json.loads((artifact_dir / "agent_meta.json").read_text("utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(meta, dict) and is_process_alive(meta, artifact_dir)


def _own_times(values: Sequence[str], start: datetime | None) -> list[datetime]:
    """Parse *values*, leaving out submissions inherited from before *start*."""
    times = (_parse(value) for value in values)
    return [
        time for time in times if time is not None and (start is None or time >= start)
    ]


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _launch_time(record: AgentArtifactRecordWire) -> str | None:
    try:
        launched = datetime.strptime(record.timestamp[:14], "%Y%m%d%H%M%S")
    except ValueError:
        return None
    return launched.replace(tzinfo=get_timezone()).isoformat()


def _resolved(path: str | Path) -> Path:
    return Path(path).expanduser().resolve()
