"""Shared agent status-bucket vocabulary tests."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from sase.ace.tui.models._agent_clan import aggregate_clan_status
from sase.agent.status_buckets import (
    ACTIVE_AGENT_STATUSES,
    AGENT_STATUS_BUCKETS,
    _AgentGroupStatus,
    AgentGroupStatusEntry,
    HANDOFF_SETTLED_STATUSES,
    LEGEND_APPROVED_STATUS,
    LEGEND_FAILED_STATUS,
    PENDING_PLAN_REVIEW_STATUSES,
    PLAN_EXECUTION_FAILED_STATUSES,
    aggregate_agent_group_bucket,
    aggregate_agent_group_effective_status,
    aggregate_agent_group_status,
    aggregate_clan_member_status,
    agent_group_status,
    agent_is_asking,
    agent_status_bucket,
    is_pending_plan_review_status,
    pending_plan_status_for_tier,
    runner_slot_display_status,
    status_bucket_for_values,
)


@dataclass
class _AgentStatusRow:
    status: str
    retried_as_timestamp: str | None = None
    status_bucket: str | None = None


@pytest.mark.parametrize(
    ("tier", "expected"),
    [
        ("tale", "TALE"),
        (" TALE ", "TALE"),
        ("epic", "EPIC"),
        ("legend", "LEGEND"),
        (" LEGEND ", "LEGEND"),
        (None, "PLAN"),
    ],
)
def test_pending_plan_status_for_tier(tier: str | None, expected: str) -> None:
    assert pending_plan_status_for_tier(tier) == expected


@pytest.mark.parametrize("status", PENDING_PLAN_REVIEW_STATUSES)
def test_pending_plan_review_statuses_share_semantics(status: str) -> None:
    assert is_pending_plan_review_status(status)
    assert agent_is_asking(status)
    assert status_bucket_for_values(status) == "Stopped"


def test_hijacked_status_is_stopped_and_needs_user_action() -> None:
    assert status_bucket_for_values("HIJACKED") == "Stopped"
    assert agent_is_asking("HIJACKED")


@pytest.mark.parametrize("status", ["ESCALATED", "CONTINUED"])
def test_hijack_handoff_settlement_buckets_as_running(status: str) -> None:
    assert status_bucket_for_values(status) == "Running"


def test_non_pending_status_is_not_pending_plan_review() -> None:
    assert not is_pending_plan_review_status("PLAN APPROVED")
    assert not is_pending_plan_review_status(None)


def test_pending_plan_review_statuses_put_legend_first() -> None:
    assert PENDING_PLAN_REVIEW_STATUSES == ("LEGEND", "EPIC", "TALE", "PLAN")


def test_legend_status_buckets_and_sets() -> None:
    from sase.core.agent_cleanup_wire import DISMISSABLE_STATUSES

    assert LEGEND_FAILED_STATUS in PLAN_EXECUTION_FAILED_STATUSES
    assert LEGEND_APPROVED_STATUS in HANDOFF_SETTLED_STATUSES
    assert LEGEND_APPROVED_STATUS in ACTIVE_AGENT_STATUSES
    assert "LEGEND CREATED" in DISMISSABLE_STATUSES
    assert status_bucket_for_values("LEGEND") == "Stopped"
    assert status_bucket_for_values("LEGEND APPROVED") == "Running"
    assert status_bucket_for_values("LEGEND FAILED") == "Failed"
    assert status_bucket_for_values("LEGEND CREATED") == "Done"
    assert status_bucket_for_values("LEGEND CREATED √") == "Done"


def test_owner_status_glyphs_do_not_leave_terminal_rows_in_running() -> None:
    assert status_bucket_for_values("EPIC CREATED √") == "Done"
    assert status_bucket_for_values("TALE DONE") == "Done"


def test_agent_status_bucket_uses_valid_override_for_unknown_status() -> None:
    row = _AgentStatusRow(status="MONITORED", status_bucket="Done")

    assert agent_status_bucket(row) == "Done"


def test_agent_status_bucket_ignores_unknown_override() -> None:
    row = _AgentStatusRow(status="FAILED", status_bucket="Bogus")

    assert agent_status_bucket(row) == "Failed"


@pytest.mark.parametrize("status", ["WAITING", "QUEUED"])
def test_live_runner_slot_waiter_displays_queued(status: str) -> None:
    assert runner_slot_display_status(status, slot_queued=True) == "QUEUED"


def test_wait_without_live_slot_request_displays_waiting() -> None:
    assert runner_slot_display_status("QUEUED", slot_queued=False) == "WAITING"


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ([], None),
        (["WAITING"], "WAITING"),
        (["QUEUED"], "QUEUED"),
        (["QUEUED", "WAITING"], "QUEUED"),
        (["QUEUED", "WAITING", "DONE"], "QUEUED"),
        (["QUEUED", "DONE"], "QUEUED"),
        (["WAITING", "DONE"], "WAITING"),
        (["DONE", "STOPPED", "PLAN REJECTED"], "DONE"),
        (["UNKNOWN"], "RUNNING"),
        (["QUEUED", "WAITING", "QUESTION"], "QUESTION"),
        (["QUEUED", "WAITING", "WAITING INPUT"], "QUESTION"),
        (["QUEUED", "WAITING", "PLAN"], "PLAN"),
        (["QUEUED", "WAITING", "TALE"], "TALE"),
        (["QUEUED", "WAITING", "EPIC"], "EPIC"),
        (["QUEUED", "WAITING", "LEGEND"], "LEGEND"),
        (["QUEUED", "WAITING", "FAILED"], "FAILED"),
        (["QUEUED", "WAITING", "KILLED"], "FAILED"),
        (["QUEUED", "WAITING", "RUNNING"], "RUNNING"),
        (["QUEUED", "WAITING", "STARTING"], "RUNNING"),
    ],
)
def test_aggregate_agent_group_status_priority(
    statuses: list[str],
    expected: str | None,
) -> None:
    assert aggregate_agent_group_status(statuses) == expected
    assert aggregate_clan_status(statuses) == expected


def test_aggregate_agent_group_bucket_honors_effective_override() -> None:
    assert (
        aggregate_agent_group_bucket((("TALE APPROVED", "Done"), ("TALE DONE", "Done")))
        == "Done"
    )


def test_aggregate_agent_group_effective_status_honors_override() -> None:
    assert aggregate_agent_group_effective_status((("MONITORED", "Done"),)) == "DONE"


@pytest.mark.parametrize(
    "statuses",
    [
        ("WAITING", "DONE"),
        ("QUEUED", "WAITING", "DONE"),
        ("STARTING", "DONE"),
        ("PLAN", "WAITING"),
        ("TALE", "EPIC"),
        ("FAILED", "RUNNING"),
        ("UNKNOWN",),
    ],
)
def test_aggregate_agent_group_bucket_matches_status_aggregate_without_overrides(
    statuses: tuple[str, ...],
) -> None:
    aggregate_status = aggregate_agent_group_status(statuses)
    assert aggregate_status is not None
    assert aggregate_agent_group_bucket(
        (status, status_bucket_for_values(status)) for status in statuses
    ) == status_bucket_for_values(aggregate_status)


def test_aggregate_agent_group_bucket_empty_input_returns_none() -> None:
    assert aggregate_agent_group_bucket(()) is None


@pytest.mark.parametrize(
    ("status", "expected"),
    [("KILLED", "Failed"), ("WAITING INPUT", "Stopped")],
)
def test_aggregate_agent_group_bucket_preserves_special_status_paths(
    status: str,
    expected: str,
) -> None:
    assert (
        aggregate_agent_group_bucket(((status, status_bucket_for_values(status)),))
        == expected
    )


@pytest.mark.parametrize("bucket", AGENT_STATUS_BUCKETS)
def test_custom_label_takes_its_effective_bucket(bucket: str) -> None:
    """A label no table knows aggregates as the bucket its row declares."""
    expected = "Running" if bucket == "Starting" else bucket

    assert aggregate_agent_group_bucket((("CUSTOM LABEL", bucket),)) == expected


@pytest.mark.parametrize("status", ["RUNNING", "TESTING", "WORKING PLAN", "RETRYING"])
def test_clan_status_source_lone_in_flight_member(status: str) -> None:
    entries = [
        (status, status_bucket_for_values(status)),
        ("DONE", "Done"),
        ("WAITING", "Waiting"),
    ]
    assert agent_group_status(entries).clan_source_index == 0
    assert aggregate_clan_member_status(entries) == status


def test_clan_status_source_lone_starting_member() -> None:
    entries = [("STARTING", "Starting"), ("DONE", "Done")]
    assert agent_group_status(entries).clan_source_index == 0
    assert aggregate_clan_member_status(entries) == "STARTING"


def test_clan_status_source_starting_plus_running_has_no_source() -> None:
    entries = [("STARTING", "Starting"), ("RUNNING", "Running")]
    assert agent_group_status(entries).clan_source_index is None
    assert aggregate_clan_member_status(entries) == "RUNNING"


@pytest.mark.parametrize(
    ("higher", "expected", "source"),
    [("FAILED", "FAILED", None), ("QUESTION", "QUESTION", 1), ("PLAN", "PLAN", 1)],
)
def test_clan_status_source_defers_to_attention_member(
    higher: str, expected: str, source: int | None
) -> None:
    entries = [
        ("TESTING", "Running"),
        (higher, status_bucket_for_values(higher)),
    ]
    assert agent_group_status(entries).clan_source_index == source
    assert aggregate_clan_member_status(entries) == expected


def test_clan_status_source_lone_failed_override_label() -> None:
    entries = [("TESTED", "Failed"), ("WAITING", "Waiting"), ("DONE", "Done")]
    assert agent_group_status(entries).clan_source_index == 0
    assert aggregate_clan_member_status(entries) == "TESTED"


@pytest.mark.parametrize(
    "entries",
    [
        [("QUEUED", "Queued"), ("WAITING", "Waiting")],
        [("DONE", "Done"), ("WAITING", "Waiting")],
        [("QUEUED", "Queued")],
    ],
)
def test_clan_status_source_none_without_relevant_member(
    entries: list[tuple[str, str]],
) -> None:
    assert agent_group_status(entries).clan_source_index is None
    assert aggregate_clan_member_status(entries) == (
        aggregate_agent_group_effective_status(entries)
    )


def test_clan_status_source_empty_returns_none() -> None:
    assert agent_group_status([]).clan_source_index is None
    assert aggregate_clan_member_status([]) is None


_GATE = ("UPDATE SASE?", "Stopped")


@pytest.mark.parametrize(
    "siblings",
    [
        [("RUNNING", "Running")],
        [("STARTING", "Starting")],
        [("FAILED", "Failed")],
        [("RUNNING", "Running"), ("TESTING", "Running")],
        [("RUNNING", "Running"), ("FAILED", "Failed"), ("DONE", "Done")],
        [("QUESTION", "Running", True)],
        [("WAITING INPUT", "Running", True)],
    ],
)
def test_clan_shows_its_lone_stopped_member(
    siblings: list[AgentGroupStatusEntry],
) -> None:
    entries = [*siblings, _GATE]

    assert agent_group_status(entries).clan_source_index == len(siblings)
    assert aggregate_clan_member_status(entries) == "UPDATE SASE?"
    assert aggregate_agent_group_bucket(entries) == "Stopped"


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        ([_GATE, ("SUDO?", "Stopped")], "QUESTION"),
        ([_GATE, ("TALE", "Stopped")], "QUESTION"),
        ([_GATE, ("WAITING INPUT", "Running")], "QUESTION"),
        ([_GATE, ("WAITING INPUT", "Running"), ("RUNNING", "Running")], "QUESTION"),
        ([("PLAN", "Stopped"), ("HIJACKED", "Stopped")], "PLAN"),
        ([("WAITING INPUT", "Running")], "QUESTION"),
        ([("WAITING INPUT", "Running"), ("DONE", "Done")], "QUESTION"),
    ],
)
def test_clan_stays_generic_without_one_stopped_request(
    entries: list[AgentGroupStatusEntry], expected: str
) -> None:
    assert agent_group_status(entries).clan_source_index is None
    assert aggregate_clan_member_status(entries) == expected
    assert aggregate_agent_group_bucket(entries) == "Stopped"


@pytest.mark.parametrize("label", ["QUESTION", "WAITING INPUT"])
def test_live_monitor_label_is_running_work(label: str) -> None:
    entries: list[AgentGroupStatusEntry] = [
        (label, "Running", True),
        ("DONE", "Done"),
    ]

    assert agent_group_status(entries) == _AgentGroupStatus("RUNNING", "Running", 0)
    assert aggregate_clan_member_status(entries) == label


def test_explicit_running_question_is_not_a_request() -> None:
    entries = [("QUESTION", "Running"), ("DONE", "Done")]

    assert agent_group_status(entries) == _AgentGroupStatus("RUNNING", "Running", 0)


def test_explicit_stopped_waiting_input_is_mirrored() -> None:
    entries = [("RUNNING", "Running"), ("WAITING INPUT", "Stopped")]

    assert agent_group_status(entries).clan_source_index == 1
    assert aggregate_clan_member_status(entries) == "WAITING INPUT"


@pytest.mark.parametrize("status", ["HIJACKED", "INTERRUPTED"])
@pytest.mark.parametrize(
    ("sibling", "expected"),
    [
        ("DONE", None),
        ("RUNNING", None),
        ("FAILED", None),
        ("PLAN", "PLAN"),
        ("QUESTION", "QUESTION"),
    ],
)
def test_effective_stopped_status_ranks_between_review_and_failure(
    status: str, sibling: str, expected: str | None
) -> None:
    entries = [(status, "Stopped"), (sibling, status_bucket_for_values(sibling))]

    for ordered in (entries, entries[::-1]):
        assert aggregate_agent_group_effective_status(ordered) == (expected or status)
        assert aggregate_agent_group_bucket(ordered) == "Stopped"
    assert agent_group_status(entries).clan_source_index == (None if expected else 0)


def test_mixed_effective_stopped_statuses_use_generic_question() -> None:
    entries = [("HIJACKED", "Stopped"), ("INTERRUPTED", "Stopped")]

    for ordered in (entries, entries[::-1]):
        assert agent_group_status(ordered) == _AgentGroupStatus(
            "QUESTION", "Stopped", None
        )
    assert agent_group_status(entries[:1] * 2) == _AgentGroupStatus(
        "HIJACKED", "Stopped", None
    )


def test_settled_interrupted_monitor_does_not_outrank_running_member() -> None:
    entries = [("INTERRUPTED", "Done"), ("RUNNING", "Running")]

    assert agent_group_status(entries) == _AgentGroupStatus("RUNNING", "Running", 1)
    assert aggregate_agent_group_bucket(entries[:1]) == "Done"


@pytest.mark.parametrize("label", ["HIJACKED", "INTERRUPTED"])
@pytest.mark.parametrize(
    ("sibling", "expected"),
    [
        ("DONE", "RUNNING"),
        ("RUNNING", "RUNNING"),
        ("FAILED", "FAILED"),
        ("WAITING", "WAITING"),
        ("PLAN", "PLAN"),
    ],
)
def test_label_only_aggregate_ignores_authored_stopped_labels(
    label: str, sibling: str, expected: str
) -> None:
    assert aggregate_agent_group_status([label, sibling]) == expected
    assert aggregate_agent_group_status([sibling, label]) == expected


def test_aggregate_strips_glyphs_but_clan_keeps_the_exact_label() -> None:
    entries = [("UPDATE SASE? ★", "Stopped"), ("EPIC CREATED √", "Done")]

    assert aggregate_agent_group_status(["EPIC CREATED √", "DONE"]) == "DONE"
    assert aggregate_clan_member_status(entries) == "UPDATE SASE? ★"
