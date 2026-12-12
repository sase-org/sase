"""Work out whether an interrupted follow-up launch really happened.

A launch moves its delivery record to ``dispatching`` before it spawns
anything. A supervisor that dies there leaves a record that looks launched but
may have no child behind it. Nothing relaunches such a delivery; this module
decides from durable evidence instead:

* ``launched``: the child acknowledged the delivery, the spawn was recorded, or
  an agent with the reserved name exists in the lane.
* ``starting``: no evidence yet, but the dispatch is recent enough that the
  child may still be booting.
* ``unproven``: no evidence, and the child has had long enough to show up.
* ``refused``: the delivery was already fenced, so no child can adopt it.
* ``none``: nothing was dispatched, so an ordinary settlement may launch.

A child must claim its delivery before it calls a provider, so fencing an
unproven delivery also refuses a child that was spawned but never recorded.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sase.continuation_capture.rollout import (
    monitor_continuation_records_enabled_for_meta,
)
from sase.core.process_identity import current_boot_time_utc
from sase.core.time import parse_local

from .delivery import (
    delivery_store_lock,
    load_delivery_records,
    transition_delivery,
    write_delivery_record_locked,
)
from .delivery_receipts import load_receiver_launch

#: How long a dispatched follow-up may take to leave its first evidence.
FOLLOWUP_DISPATCH_GRACE_SECONDS = 60.0
_EVIDENCE_POLL_SECONDS = 1.0

_ADOPTED_DISPOSITIONS = frozenset({"acknowledged", "settled"})
_FENCED_DISPOSITIONS = frozenset({"cancelled", "nonlaunchable", "needs_attention"})

_LaunchVerdict = Literal["none", "launched", "starting", "unproven", "refused"]
#: Which delivery decides when a monitor has more than one.
_VERDICT_RANK: Mapping[str, int] = {
    "none": 0,
    "refused": 1,
    "unproven": 2,
    "starting": 3,
    "launched": 4,
}


@dataclass(frozen=True, slots=True)
class FollowupLaunchEvidence:
    """What the durable record says about one monitor's follow-up launch."""

    verdict: _LaunchVerdict
    agent_name: str | None = None
    workspace_degraded: bool = False
    reason: str | None = None


_NOTHING_DISPATCHED = FollowupLaunchEvidence("none")


def followup_launch_evidence(
    artifacts_dir: str,
    meta: Mapping[str, Any],
    *,
    project_name: str | None,
) -> FollowupLaunchEvidence:
    """Return what is known about this monitor's follow-up launch.

    Costs one directory check for a monitor that never created a delivery
    record, which is every first settlement.
    """
    if not monitor_continuation_records_enabled_for_meta(meta):
        agent = _text(meta.get("monitor_followup_agent"))
        if agent is None:
            return _NOTHING_DISPATCHED
        return FollowupLaunchEvidence("launched", agent_name=agent)

    best = _NOTHING_DISPATCHED
    for record in _continue_deliveries(artifacts_dir):
        found = _delivery_evidence(
            artifacts_dir, meta, record, project_name=project_name
        )
        if found.verdict == "launched":
            return found
        if _VERDICT_RANK[found.verdict] > _VERDICT_RANK[best.verdict]:
            best = found
    return best


def await_followup_launch_evidence(
    artifacts_dir: str,
    meta: Mapping[str, Any],
    *,
    project_name: str | None,
) -> FollowupLaunchEvidence:
    """Return launch evidence, waiting out a child that may still be booting.

    For callers that cannot defer to a later pass. Never returns ``starting``.
    """
    deadline = time.monotonic() + FOLLOWUP_DISPATCH_GRACE_SECONDS
    while True:
        evidence = followup_launch_evidence(
            artifacts_dir, meta, project_name=project_name
        )
        if evidence.verdict != "starting":
            return evidence
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return replace(evidence, verdict="unproven")
        time.sleep(min(_EVIDENCE_POLL_SECONDS, remaining))


def fence_open_deliveries(
    artifacts_dir: str,
    *,
    reason: str,
    include_undispatched: bool,
) -> FollowupLaunchEvidence | None:
    """Move this monitor's open deliveries to ``needs_attention``.

    Fences dispatched follow-ups, and with *include_undispatched* also the ones
    still waiting to be dispatched and any unfinished host completion, so no
    later pass can act on them. Everything is re-read under the delivery lock
    first: if a child recorded itself in the meantime, nothing is fenced and its
    evidence is returned instead.
    """
    if not load_delivery_records(artifacts_dir):
        return None
    with delivery_store_lock(artifacts_dir):
        to_fence: list[dict[str, Any]] = []
        for record in load_delivery_records(artifacts_dir):
            disposition = str(record.get("disposition") or "")
            if disposition in _FENCED_DISPOSITIONS:
                continue
            if record.get("selected_action") != "continue":
                if include_undispatched and disposition != "settled":
                    to_fence.append(record)
            elif _adopted_or_spawned(artifacts_dir, record):
                return _launched(record)
            elif include_undispatched or disposition == "dispatching":
                to_fence.append(record)
        for record in to_fence:
            write_delivery_record_locked(
                artifacts_dir,
                transition_delivery(record, "needs_attention", reason=reason),
            )
    return None


def _delivery_evidence(
    artifacts_dir: str,
    meta: Mapping[str, Any],
    record: Mapping[str, Any],
    *,
    project_name: str | None,
) -> FollowupLaunchEvidence:
    disposition = str(record.get("disposition") or "")
    identity = _receiver(record)
    if disposition in _FENCED_DISPOSITIONS:
        return FollowupLaunchEvidence(
            "refused",
            agent_name=identity,
            reason=_text(record.get("disposition_reason")) or disposition,
        )
    if _adopted_or_spawned(artifacts_dir, record):
        return _launched(record)
    if disposition != "dispatching":
        return _NOTHING_DISPATCHED
    if identity is not None and (
        meta.get("monitor_followup_agent") == identity
        or _registered_in_lane(project_name, meta.get("agent_session"), identity)
    ):
        return _launched(record)
    return FollowupLaunchEvidence(
        "starting" if _may_still_be_starting(record) else "unproven",
        agent_name=identity,
        reason=(
            f"follow-up {identity or 'agent'} was dispatched, but nothing shows it "
            "started before the monitor supervisor died"
        ),
    )


def _continue_deliveries(artifacts_dir: str) -> list[dict[str, Any]]:
    return [
        record
        for record in load_delivery_records(artifacts_dir)
        if record.get("selected_action") == "continue"
    ]


def _launched(record: Mapping[str, Any]) -> FollowupLaunchEvidence:
    return FollowupLaunchEvidence(
        "launched",
        agent_name=_receiver(record),
        workspace_degraded=bool(record.get("workspace_degraded")),
    )


def _adopted_or_spawned(artifacts_dir: str, record: Mapping[str, Any]) -> bool:
    disposition = str(record.get("disposition") or "")
    if disposition in _ADOPTED_DISPOSITIONS:
        return True
    if disposition != "dispatching":
        return False
    if record.get("workspace_identity"):
        return True
    key = record.get("key")
    receipt = load_receiver_launch(artifacts_dir, key) if key else None
    return receipt is not None and receipt.get("identity") == _receiver(record)


def _registered_in_lane(project_name: str | None, lane: object, identity: str) -> bool:
    """Return whether an agent named *identity* exists in the monitor's lane.

    Uses the lane-scoped index query: a whole-project read takes seconds on a
    long-lived host.
    """
    if not project_name or not isinstance(lane, str) or not lane:
        return False
    # Deferred: the store module imports reconciliation, which reaches here.
    from . import store

    return any(
        record.agent_meta is not None
        and record.agent_meta.agent_session == lane
        and record.agent_meta.name == identity
        for record in store.project_records(project_name, agent_session=lane)
    )


def _may_still_be_starting(record: Mapping[str, Any]) -> bool:
    dispatched_at = _dispatched_at(record)
    if dispatched_at is None:
        return False
    # ``abs`` bounds the wait when the clock moved backwards since the dispatch.
    if abs(_utc_now() - dispatched_at) >= timedelta(
        seconds=FOLLOWUP_DISPATCH_GRACE_SECONDS
    ):
        return False
    boot_time = current_boot_time_utc()
    return boot_time is None or dispatched_at >= boot_time


def _dispatched_at(record: Mapping[str, Any]) -> datetime | None:
    history = record.get("attempt_history")
    if not isinstance(history, list):
        return None
    for attempt in reversed(history):
        if isinstance(attempt, Mapping) and attempt.get("status") == "dispatching":
            return parse_local(_text(attempt.get("recorded_at")))
    return None


def _receiver(record: Mapping[str, Any]) -> str | None:
    return _text(record.get("acknowledged_by")) or _text(
        record.get("reserved_identity")
    )


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def _utc_now() -> datetime:
    return datetime.now(UTC)


__all__ = [
    "FOLLOWUP_DISPATCH_GRACE_SECONDS",
    "FollowupLaunchEvidence",
    "await_followup_launch_evidence",
    "fence_open_deliveries",
    "followup_launch_evidence",
]
