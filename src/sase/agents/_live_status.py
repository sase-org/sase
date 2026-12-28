"""Shared live-status presentation for ``sase agent show`` and drain text.

List JSON stays intact. This helper only formats the current live blockers
from an ``AgentListEntry``. After a wait releases, authored metadata is
ignored so stale ``wait_for`` fields do not keep printing.
"""

from __future__ import annotations

from collections.abc import Sequence

from sase.agent.status_buckets import REBOOT_PAUSED_STATUS
from sase.integrations._agent_list_entry_models import AgentListEntry, AgentWaitInfo
from sase.integrations.agent_live_entry import UNAVAILABLE_STATUS

_WAIT_LIVE_STATUSES = frozenset({"WAITING"})
_QUEUE_LIVE_STATUSES = frozenset({"QUEUED"})


def live_status_label(entry: AgentListEntry | None) -> str:
    """Return the list-view status token, or ``UNAVAILABLE`` when missing."""
    if entry is None:
        return UNAVAILABLE_STATUS
    if entry.paused_for_reboot:
        return REBOOT_PAUSED_STATUS
    return entry.status or UNAVAILABLE_STATUS


def compact_wait_text(
    entry: AgentListEntry,
    *,
    context_name: str | None = None,
) -> str | None:
    """Return a one-line blocker summary, or ``None`` when none is live."""
    status = entry.status
    if status in _QUEUE_LIVE_STATUSES:
        return _compact_queue_text(entry)
    if status in _WAIT_LIVE_STATUSES:
        return _compact_waiting_text(entry.wait, context_name=context_name)
    return None


def wait_detail_rows(entry: AgentListEntry) -> list[tuple[str, str]]:
    """Return labeled detail rows preserving each wait target's type."""
    status = entry.status
    if status in _QUEUE_LIVE_STATUSES:
        return _queue_detail_rows(entry)
    if status not in _WAIT_LIVE_STATUSES:
        return []
    rows: list[tuple[str, str]] = []
    wait = entry.wait
    for name in wait.wait_for:
        rows.append(("Agent", name))
    for name in wait.wait_for_beads:
        rows.append(("Bead", name))
    for name in wait.wait_for_hoods:
        rows.append(("Hood", name))
    for name in wait.wait_for_epics_of:
        rows.append(("Epic", name))
    for follow in wait.epic_follows:
        target = str(follow.get("target") or "").strip()
        state = str(follow.get("state") or "").strip()
        if target:
            label = f"{target} ({state})" if state else target
            rows.append(("Follow", label))
    time_label = _time_wait_label(wait)
    if time_label:
        rows.append(("Time", time_label))
    return rows


def compact_agent_name(name: str, *, context: str | None) -> str:
    """Shorten *name* against *context* when they share a hood prefix."""
    if not context:
        return name
    prefix = _shared_hood_prefix(context, name)
    if prefix is None:
        return name
    suffix = name[len(prefix) :]
    return suffix if suffix.startswith(".") else name


def _compact_agent_names(names: Sequence[str], *, context: str | None) -> list[str]:
    """Compact names, falling back to full spellings when the short forms collide."""
    compacted = [compact_agent_name(name, context=context) for name in names]
    if len(set(compacted)) != len(compacted):
        return list(names)
    return compacted


def format_step_duration_ms(elapsed_ms: int) -> str:
    """Render a measured step duration for one-line progress text."""
    ms = max(0, int(elapsed_ms))
    if ms < 1000:
        return f"{ms}ms"
    seconds = ms / 1000
    if seconds < 10:
        return f"{seconds:.1f}s"
    return f"{int(round(seconds))}s"


def provider_display_name(provider: str | None) -> str:
    """Return a short title-cased provider label for compact drain text."""
    if not provider:
        return "unknown"
    return provider[:1].upper() + provider[1:]


def _compact_waiting_text(
    wait: AgentWaitInfo, *, context_name: str | None
) -> str | None:
    names = _unique_wait_names(wait)
    time_label = _time_wait_label(wait)
    if not names and not time_label:
        return None
    parts: list[str] = []
    if names:
        compacted = _compact_agent_names(names, context=context_name)
        parts.append("waiting for " + ", ".join(compacted))
    if time_label:
        parts.append(time_label)
    return " · ".join(parts)


def _unique_wait_names(wait: AgentWaitInfo) -> list[str]:
    seen: set[str] = set()
    names: list[str] = []
    for name in (
        *wait.wait_for,
        *wait.wait_for_beads,
        *wait.wait_for_hoods,
        *wait.wait_for_epics_of,
        *(
            str(follow.get("target") or "")
            for follow in wait.epic_follows
            if follow.get("target")
        ),
    ):
        if name and name not in seen:
            seen.add(name)
            names.append(name)
    return names


def _time_wait_label(wait: AgentWaitInfo) -> str | None:
    if wait.remaining_seconds is not None:
        return f"{wait.remaining_seconds}s remaining"
    if wait.wait_until:
        return f"until {wait.wait_until}"
    if wait.wait_duration_seconds is not None:
        return f"{int(wait.wait_duration_seconds)}s wait"
    return None


def _compact_queue_text(entry: AgentListEntry) -> str:
    wait = entry.wait
    position = wait.runner_slot_queue_position
    size = wait.runner_slot_queue_size
    if position is not None and size is not None:
        text = f"queued {position}/{size}"
    elif position is not None:
        text = f"queued #{position}"
    else:
        text = "queued"
    hold = wait.held_by
    if hold:
        text += f" · held by {hold}"
    blocker = _capacity_blocker_label(wait)
    if blocker:
        text += f" · {blocker}"
    return text


def _queue_detail_rows(entry: AgentListEntry) -> list[tuple[str, str]]:
    wait = entry.wait
    rows: list[tuple[str, str]] = []
    position = wait.runner_slot_queue_position
    size = wait.runner_slot_queue_size
    if position is not None and size is not None:
        rows.append(("Queue", f"{position} of {size}"))
    elif position is not None:
        rows.append(("Queue", f"#{position}"))
    if wait.held_by:
        held = wait.held_by
        if wait.hold_expires_at is not None:
            held = f"{held} (expires {wait.hold_expires_at})"
        rows.append(("Hold", held))
    blocker = _capacity_blocker_label(wait)
    if blocker:
        rows.append(("Capacity", blocker))
    return rows


def _capacity_blocker_label(wait: AgentWaitInfo) -> str | None:
    for blocker in wait.runner_capacity_blockers:
        code = blocker.get("code")
        if not isinstance(code, str) or code in {"queue-order", ""}:
            continue
        return code.replace("-", " ")
    return None


def _shared_hood_prefix(left: str, right: str) -> str | None:
    left_base = left.split("--", 1)[0]
    right_base = right.split("--", 1)[0]
    if "." not in left_base or "." not in right_base:
        return None
    hood = left_base.rsplit(".", 1)[0]
    if right_base.rsplit(".", 1)[0] != hood:
        return None
    if not right.startswith(hood):
        return None
    return hood
