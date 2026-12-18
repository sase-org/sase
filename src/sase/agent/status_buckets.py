"""Shared status bucket semantics for agent lists."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Protocol

from sase.core.rust import require_rust_binding

AGENT_STATUS_BUCKETS: tuple[str, ...] = (
    "Stopped",
    "Failed",
    "Starting",
    "Running",
    "Queued",
    "Waiting",
    "Done",
)

AGENT_STATUS_BUCKET_GLYPHS: dict[str, str] = {
    "Stopped": "▲",
    "Starting": "◐",
    "Running": "▶",
    "Queued": "…",
    "Waiting": "⏳",
    "Failed": "✗",
    "Done": "✓",
}

#: Amber recovery glyph for update-skew auto-restart surfaces. Defined here
#: (a leaf module already in the TUI closure) so TUI code need not import
#: the auto-restart package at module scope; that package re-exports it.
UPDATE_RECOVERY_GLYPH = "↻"

QUEUED_STATUS = "QUEUED"
QUEUED_STATUS_BUCKET = "Queued"
QUEUED_STATUS_COLOR = "#5F87FF"
PRE_RUN_WAIT_STATUSES: frozenset[str] = frozenset({"WAITING", QUEUED_STATUS})

PLAN_APPROVED_STATUS = "PLAN APPROVED"
TALE_APPROVED_STATUS = "TALE APPROVED"
EPIC_APPROVED_STATUS = "EPIC APPROVED"
LEGEND_APPROVED_STATUS = "LEGEND APPROVED"
PLAN_COMMITTED_STATUS = "PLAN COMMITTED"
PLAN_FAILED_STATUS = "PLAN FAILED"
EPIC_FAILED_STATUS = "EPIC FAILED"
LEGEND_FAILED_STATUS = "LEGEND FAILED"
PLAN_EXECUTION_FAILED_STATUSES: frozenset[str] = frozenset(
    {PLAN_FAILED_STATUS, EPIC_FAILED_STATUS, LEGEND_FAILED_STATUS}
)
WORKING_PLAN_STATUS = "WORKING PLAN"
WORKING_TALE_STATUS = "WORKING TALE"
FEEDBACK_STATUS = "FEEDBACK"

PENDING_PLAN_STATUS = "PLAN"
PENDING_TALE_STATUS = "TALE"
PENDING_EPIC_STATUS = "EPIC"
PENDING_LEGEND_STATUS = "LEGEND"
#: Pending-review statuses in display-priority order (largest ask first).
PENDING_PLAN_REVIEW_STATUSES: tuple[str, ...] = (
    PENDING_LEGEND_STATUS,
    PENDING_EPIC_STATUS,
    PENDING_TALE_STATUS,
    PENDING_PLAN_STATUS,
)
PENDING_PLAN_REVIEW_STATUS_SET: frozenset[str] = frozenset(PENDING_PLAN_REVIEW_STATUSES)

APPROVED_PLAN_STATUSES: frozenset[str] = frozenset(
    {PLAN_APPROVED_STATUS, TALE_APPROVED_STATUS}
)
ANSWERED_STATUS = "ANSWERED"
#: Settled shell statuses that mean the shell handed its work to a successor
#: agent rather than finishing it.  A shell row carrying one of these must keep
#: the bucket its status implies (``Running``) instead of the terminal bucket
#: its shell state implies, so approving a plan never files the agent session under
#: ``Done`` while the follow-up agent is still coming up.
HANDOFF_SETTLED_STATUSES: frozenset[str] = APPROVED_PLAN_STATUSES | frozenset(
    {
        EPIC_APPROVED_STATUS,
        LEGEND_APPROVED_STATUS,
        ANSWERED_STATUS,
        "ESCALATED",
        "CONTINUED",
    }
)
WORKING_PLAN_STATUSES: frozenset[str] = frozenset(
    {WORKING_PLAN_STATUS, WORKING_TALE_STATUS}
)
#: Display labels the Agents tab paints over a live session member whose runner
#: status is ``RUNNING`` (see ``active_approved_plan_handoff_status``).
#: ``EPIC APPROVED`` and ``PLAN COMMITTED`` also label settled rows, so a label
#: here is evidence of ``RUNNING`` only together with a live process.
RUNNING_DISPLAY_ALIAS_STATUSES: frozenset[str] = WORKING_PLAN_STATUSES | frozenset(
    {EPIC_APPROVED_STATUS, LEGEND_APPROVED_STATUS, PLAN_COMMITTED_STATUS}
)
ACTIVE_PLAN_HANDOFF_STATUSES: frozenset[str] = (
    APPROVED_PLAN_STATUSES | WORKING_PLAN_STATUSES
)
AUTO_APPROVE_ELIGIBLE_STATUSES: frozenset[str] = frozenset(
    {
        "STARTING",
        "RUNNING",
        *PENDING_PLAN_REVIEW_STATUSES,
        *ACTIVE_PLAN_HANDOFF_STATUSES,
        "WAITING",
        QUEUED_STATUS,
        "QUESTION",
    }
)
#: Statuses that mean an agent process is actually in flight.  This is
#: deliberately narrower than the ``Running`` bucket used by filters: sticky
#: approved planner statuses bucket as running for query purposes, but the
#: planner process has finished by the time those labels are displayed.
ACTIVE_AGENT_STATUSES: frozenset[str] = frozenset(
    {
        "STARTING",
        "RUNNING",
        "RETRYING",
        "RESTARTING",
        "ANSWERED",
        WORKING_PLAN_STATUS,
        WORKING_TALE_STATUS,
        EPIC_APPROVED_STATUS,
        LEGEND_APPROVED_STATUS,
        PLAN_COMMITTED_STATUS,
    }
)

#: Statuses where an agent is paused for explicit human input.  This is
#: intentionally narrower than ``needs:input`` query matching, which also
#: includes execution states such as ``PLAN APPROVED``.
AGENT_ASKING_STATUSES: frozenset[str] = frozenset(
    PENDING_PLAN_REVIEW_STATUS_SET | {"QUESTION", "WAITING INPUT", "HIJACKED"}
)

# Status mapping for status bucketing.  The semantic line is:
# **Stopped** = the agent has stopped and is waiting for you to act;
# **Failed** = terminal failure; everything else is a state the agent is
# moving through on its own.
#
# Members of Stopped:
#   * ``PLAN`` / ``TALE`` / ``EPIC`` / ``LEGEND`` — a submitted plan is waiting for review
#   * ``QUESTION`` — the agent has explicitly paused for an answer
#
# ``FAILED`` statuses are terminal failure states and always land in
# **Failed**, independent of retry-chain lineage.
#
# ``PLAN DONE``, ``TALE DONE``, ``PLAN REJECTED``, ``EPIC CREATED``, and
# ``LEGEND CREATED`` are
# post-plan handoff states: the planning work is finished and any code work
# has been spun off, so they read as **Done**.  ``PLAN APPROVED`` /
# ``TALE APPROVED`` and the coder-specific ``WORKING PLAN`` /
# ``WORKING TALE`` statuses are actively executing states and read as
# **Running**.
#
# ``STOPPED`` is a terminal, non-error state for a repeat-chain slot a
# predecessor's ``STOP`` skipped.  It reads as **Done** (finished, not failed,
# nothing for the user to act on) — it is intentionally *not* a member of
# ``_STOPPED_STATUSES`` (those are actionable input pauses).
_STOPPED_STATUSES: frozenset[str] = frozenset(
    PENDING_PLAN_REVIEW_STATUS_SET | {"QUESTION"}
)

#: Terminal statuses — agents that have finished and have a meaningful
#: ``stop_time``.  Shared by TUI date bucketing (which sorts these by
#: ``stop_time`` rather than ``start_time``) and status bucketing (which maps
#: these into the ``Done`` bucket).
_TERMINAL_STATUSES: frozenset[str] = frozenset(
    {
        "DONE",
        "PLAN DONE",
        "TALE DONE",
        "PLAN REJECTED",
        "EPIC CREATED",
        "LEGEND CREATED",
        "STOPPED",
        FEEDBACK_STATUS,
    }
)

# TODO(@user): confirm needs:input mapping. Initial set drawn from
# sdd/tales/202604/agents_tab_query_filters.md — covers the statuses where the
# agent is paused awaiting user input rather than running or terminal.
_NEEDS_INPUT_STATUSES: frozenset[str] = frozenset(
    {"QUESTION", "WAITING INPUT"} | ACTIVE_PLAN_HANDOFF_STATUSES
)


def agent_is_asking(status: str | None) -> bool:
    """Return whether *status* represents a human-input pause."""
    return (status or "") in AGENT_ASKING_STATUSES


def pending_plan_status_for_tier(tier: str | None) -> str:
    """Return the pending-review status for an authored plan tier."""
    normalized = tier.strip().lower() if isinstance(tier, str) else ""
    if normalized == "tale":
        return PENDING_TALE_STATUS
    if normalized == "epic":
        return PENDING_EPIC_STATUS
    if normalized == "legend":
        return PENDING_LEGEND_STATUS
    return PENDING_PLAN_STATUS


def is_pending_plan_review_status(status: str | None) -> bool:
    """Return whether *status* represents a pending plan review."""
    return (status or "") in PENDING_PLAN_REVIEW_STATUS_SET


def agent_is_active(status: str | None) -> bool:
    """Return whether *status* represents an in-flight agent process."""
    return (status or "") in ACTIVE_AGENT_STATUSES


def runner_slot_display_status(
    status: str | None,
    *,
    slot_queued: bool,
) -> str:
    """Return the reversible display status for runner-slot context.

    ``QUEUED`` is derived for any live agent parked at the runner-slot
    admission gate. Persisted and scan-level statuses remain ``WAITING``.
    """
    status_text = status or ""
    if status_text not in PRE_RUN_WAIT_STATUSES:
        return status_text
    return QUEUED_STATUS if slot_queued else "WAITING"


_STATUS_PRESENTATION_GLYPHS = frozenset("√✓✔★")


def _canonical_status_text(status: str) -> str:
    """Strip trailing presentation glyphs from an owner-displayed status."""
    text = status.strip()
    while text and (text[-1] in _STATUS_PRESENTATION_GLYPHS or text[-1].isspace()):
        text = text[:-1]
    return text


def status_bucket_for_values(
    status: str | None,
    retried_as_timestamp: str | None = None,
) -> str:
    """Map a status string to a status bucket.

    ``retried_as_timestamp`` remains accepted for callers that already have
    retry metadata, but failure bucketing is based on the displayed status.

    Glyph stripping stays here; the bucket table itself lives in
    ``sase_core::agent_archive`` behind the ``status_bucket_for_status``
    binding, so this is a thin wrapper over canonical text.
    """
    del retried_as_timestamp
    canonical_status = _canonical_status_text(status or "")
    binding = require_rust_binding("status_bucket_for_status")
    bucket = binding(canonical_status)
    if not isinstance(bucket, str):
        raise TypeError("status_bucket_for_status binding returned a non-string bucket")
    return bucket


class _AgentStatusBucketRow(Protocol):
    """Minimal row shape that can carry an explicit status bucket."""

    @property
    def status(self) -> str: ...

    @property
    def retried_as_timestamp(self) -> str | None: ...

    @property
    def status_bucket(self) -> str | None: ...


def valid_status_bucket(value: str | None) -> str | None:
    """Return a recognized status bucket override, if *value* is valid."""
    if isinstance(value, str) and value in AGENT_STATUS_BUCKETS:
        return value
    return None


def agent_status_bucket(agent: _AgentStatusBucketRow) -> str:
    """Return an agent row's effective status bucket.

    Rows may carry arbitrary display statuses, so an explicit bucket wins
    when it is one of the known buckets. Malformed marker values fall back to
    the derived status mapping instead of breaking agent-list rendering.
    """
    override = valid_status_bucket(agent.status_bucket)
    if override is not None:
        return override
    return status_bucket_for_values(agent.status, agent.retried_as_timestamp)


#: Canonical status per bucket, used when a caller supplies an effective
#: bucket that intentionally overrides a row's raw status.
_BUCKET_REPRESENTATIVE_STATUS: dict[str, str] = {
    "Stopped": "QUESTION",
    "Failed": "FAILED",
    "Starting": "STARTING",
    "Running": "RUNNING",
    QUEUED_STATUS_BUCKET: QUEUED_STATUS,
    "Waiting": "WAITING",
    "Done": "DONE",
}


def aggregate_agent_group_status(statuses: Iterable[str]) -> str | None:
    """Return aggregate agent-group status in display-priority order."""
    values = tuple(statuses)
    if not values:
        return None
    if any(status in {"QUESTION", "WAITING INPUT"} for status in values):
        return "QUESTION"
    for pending_status in PENDING_PLAN_REVIEW_STATUSES:
        if pending_status in values:
            return pending_status
    buckets = tuple(status_bucket_for_values(status) for status in values)
    if "Failed" in buckets or "KILLED" in values:
        return "FAILED"
    if "Running" in buckets or "Starting" in buckets:
        return "RUNNING"
    if QUEUED_STATUS_BUCKET in buckets:
        return QUEUED_STATUS
    if "Waiting" in buckets:
        return "WAITING"
    if all(bucket == "Done" for bucket in buckets):
        return "DONE"
    return "RUNNING"


def aggregate_agent_group_bucket(
    entries: Iterable[tuple[str, str]],
) -> str | None:
    """Return the aggregate display bucket for ``(status, effective_bucket)`` rows.

    A row whose effective bucket already matches its raw status keeps that raw
    status, so the priority ladder in :func:`aggregate_agent_group_status` still
    sees the ``QUESTION`` / pending-review / ``KILLED`` special cases verbatim.
    A row whose projection deliberately overrode its bucket — a handed-off
    approved planner settles to ``Done`` — is substituted with that bucket's
    canonical status so the override survives aggregation.
    """
    aggregate = aggregate_agent_group_effective_status(entries)
    return None if aggregate is None else status_bucket_for_values(aggregate)


def aggregate_agent_group_effective_status(
    entries: Iterable[tuple[str, str]],
) -> str | None:
    """Return aggregate status after applying row-level effective buckets."""
    resolved = tuple(
        status
        if status_bucket_for_values(status) == bucket
        else _BUCKET_REPRESENTATIVE_STATUS.get(bucket, status)
        for status, bucket in entries
    )
    return aggregate_agent_group_status(resolved)


IN_FLIGHT_STATUS_BUCKETS: frozenset[str] = frozenset({"Starting", "Running"})


def clan_status_source_index(entries: Sequence[tuple[str, str]]) -> int | None:
    """Return the index of the member whose own status a clan shows, else None."""
    aggregate = aggregate_agent_group_effective_status(entries)
    if aggregate is None:
        return None
    aggregate_bucket = status_bucket_for_values(aggregate)
    relevant = tuple(
        index
        for index, (_status, bucket) in enumerate(entries)
        if bucket not in (QUEUED_STATUS_BUCKET, "Waiting", "Done")
    )
    if len(relevant) != 1:
        return None
    index = relevant[0]
    bucket = entries[index][1]
    if bucket in {"Failed", "Stopped", "Running"} and bucket == aggregate_bucket:
        return index
    if bucket == "Starting" and aggregate_bucket == "Running":
        return index
    return None


def aggregate_clan_member_status(entries: Sequence[tuple[str, str]]) -> str | None:
    """Return a clan's display status from per-member (status, bucket) entries."""
    index = clan_status_source_index(entries)
    if index is not None:
        return entries[index][0]
    return aggregate_agent_group_effective_status(entries)
