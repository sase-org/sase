"""Runner-slot marker state: priority, queue weight, and eligibility parsing.

These helpers reconcile a waiting-marker's persisted fields with a launch
directive's explicit overrides into the priority, queue-weight, and
continuous-eligibility values ``_try_claim_runner_slot`` uses to decide
admission.
"""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from sase.axe.run_agent_wait_markers import QUEUE_CAPACITY_CLEARED_KEY
from sase.core.runner_slots import DEFAULT_WAIT_PRIORITY, valid_queue_weight
from sase.core.runner_slots.urgency import URGENCY_CAPACITY_KEY


class RunnerSlotAdmissionError(RuntimeError):
    """Raised when a serial continuation requests an incompatible live claim."""


def invalid_queue_weight_error(source: str, value: object) -> RunnerSlotAdmissionError:
    return RunnerSlotAdmissionError(
        f"Invalid queue_weight in {source}: expected a non-negative finite "
        f"number (0 is valid only when explicit), got {value!r}."
    )


def queue_capacity_cleared(waiting_data: Mapping[str, Any] | None) -> bool:
    """Return whether an edit removed this queued turn's typed limit.

    The edit leaves ``queue_capacity_explicit: false`` without a number. A poll
    of a turn that never had a limit writes a zero beside it. A poll after the
    edit writes :data:`QUEUE_CAPACITY_CLEARED_KEY`, which also outlives the
    snapshot of a role's configured limit or an urgency level's.
    """
    if waiting_data is None or "slot_requested_at" not in waiting_data:
        return False
    marked = waiting_data.get(QUEUE_CAPACITY_CLEARED_KEY) is True
    if follows_current_settings(waiting_data):
        return marked
    return (
        waiting_data.get("queue_capacity_explicit") is False
        and waiting_data.get("queue_capacity_multiplier") is None
        and (
            marked
            or waiting_data.get("queue_capacity", waiting_data.get("wait_runners"))
            is None
        )
    )


def follows_current_settings(waiting_data: Mapping[str, Any]) -> bool:
    """Return whether the marker's limit only quotes a role or an urgency level."""
    return bool(
        waiting_data.get("queue_capacity_from_role")
        or waiting_data.get(URGENCY_CAPACITY_KEY)
    )


def marker_runner_condition_state(
    waiting_data: dict[str, Any] | None,
    directive_threshold: int | None,
) -> tuple[int | None, bool]:
    if queue_capacity_cleared(waiting_data):
        return None, False
    if waiting_data is not None and "slot_requested_at" in waiting_data:
        explicit = (
            waiting_data.get("queue_capacity_explicit") is True
            or waiting_data.get("wait_runners_explicit") is True
        )
        marker_value = waiting_data.get(
            "queue_capacity",
            waiting_data.get("wait_runners"),
        )
        if explicit and type(marker_value) is int and marker_value >= 0:
            return marker_value, True
        if (
            marker_queue_capacity_multiplier_state(
                waiting_data, None, integer_capacity=None
            )
            is not None
        ):
            # An edit replaced the integer that the prompt asked for.
            return None, False
    if directive_threshold is not None:
        return directive_threshold, True
    return None, False


def marker_queue_capacity_multiplier_state(
    waiting_data: dict[str, Any] | None,
    directive_multiplier: float | None,
    *,
    integer_capacity: int | None,
) -> float | None:
    """Return marker-preferred authored multiplier when no integer wins."""
    from sase.macro.queue_directive import resolve_authored_queue_capacity_multiplier

    if queue_capacity_cleared(waiting_data):
        return None
    if waiting_data is not None and "slot_requested_at" in waiting_data:
        if integer_capacity is not None:
            return None
        if "queue_capacity_multiplier" in waiting_data:
            return resolve_authored_queue_capacity_multiplier(waiting_data)
    if integer_capacity is not None:
        return None
    return directive_multiplier


def _legacy_marker_priority_explicit(waiting_data: dict[str, Any]) -> bool:
    marker_value = waiting_data.get("wait_priority")
    # Legacy markers had no explicitness flag. A non-default priority almost
    # certainly came from a user directive or edit; the default was often written
    # implicitly by the runner and must not shadow later directive metadata.
    return (
        "wait_priority_explicit" not in waiting_data
        and type(marker_value) is int
        and marker_value >= 0
        and marker_value != DEFAULT_WAIT_PRIORITY
    )


def marker_priority_state(
    waiting_data: dict[str, Any] | None,
    directive_priority: int | None,
    implied_priority: int | None = None,
) -> tuple[int, bool]:
    if waiting_data is not None and "slot_requested_at" in waiting_data:
        marker_value = waiting_data.get("wait_priority")
        marker_explicit = waiting_data.get(
            "wait_priority_explicit"
        ) is True or _legacy_marker_priority_explicit(waiting_data)
        if marker_explicit and type(marker_value) is int and marker_value >= 0:
            return marker_value, True
    if type(directive_priority) is int and directive_priority >= 0:
        return directive_priority, True
    if type(implied_priority) is int and implied_priority >= 0:
        return implied_priority, False
    return DEFAULT_WAIT_PRIORITY, False


def marker_queue_weight_state(
    waiting_data: dict[str, Any] | None,
    directive_weight: float,
    directive_explicit: bool,
) -> tuple[float, bool]:
    if waiting_data is not None and "slot_requested_at" in waiting_data:
        if waiting_data.get("queue_weight_invalid") is True:
            raise invalid_queue_weight_error(
                "waiting marker",
                waiting_data.get("queue_weight"),
            )
        if "queue_weight" in waiting_data:
            marker_explicit = waiting_data.get("queue_weight_explicit") is True
            marker_weight = valid_queue_weight(
                waiting_data.get("queue_weight"),
                explicit=marker_explicit,
            )
            if marker_weight is None:
                raise invalid_queue_weight_error(
                    "waiting marker",
                    waiting_data.get("queue_weight"),
                )
            return marker_weight, marker_explicit
    weight = valid_queue_weight(directive_weight, explicit=directive_explicit)
    if weight is None:
        raise invalid_queue_weight_error("agent metadata", directive_weight)
    return weight, directive_explicit


def continuous_eligibility_start(
    eligible_since: object,
    now: datetime,
) -> tuple[str, bool]:
    """Return a valid non-future start and whether it had to be reset."""
    if isinstance(eligible_since, str) and eligible_since:
        try:
            started = datetime.fromisoformat(eligible_since.replace("Z", "+00:00"))
        except ValueError:
            pass
        else:
            if started.tzinfo is None:
                started = started.replace(tzinfo=UTC)
            else:
                started = started.astimezone(UTC)
            normalized_now = (
                now.replace(tzinfo=UTC) if now.tzinfo is None else now.astimezone(UTC)
            )
            if started <= normalized_now:
                return eligible_since, False
    return now.isoformat(), True
