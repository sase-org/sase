"""Rootless clan model and cleanup helpers."""

from __future__ import annotations

from datetime import datetime

from sase.ace.tui.actions.agents._clan_cleanup import clan_members_for_container
from sase.ace.tui.models._agent_clan import (
    ClanStatusCounts,
    aggregate_clan_status,
    apply_clan_container_status,
    clan_failed_members,
    clan_lone_stopped_member,
    clan_member_counts,
    clan_members,
    clan_running_lane_rows,
    clan_running_members,
    clan_stopped_members,
)
from sase.ace.tui.models.agent import Agent, AgentType


def _agent(name: str, status: str, *, suffix: str | None) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=name,
        project_file="/tmp/test.sase",
        status=status,
        start_time=datetime(2026, 7, 17, 10, 0, 0),
        raw_suffix=suffix,
        agent_name=name,
        agent_clan="research",
        agent_clan_generation="20260717100000",
    )


def test_clan_aggregation_keys_members_on_agent_clan() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    running = _agent("research.one", "RUNNING", suffix="one")
    done = _agent("research.two", "DONE", suffix="two")
    outsider = _agent("other.one", "FAILED", suffix="other")
    outsider.agent_clan = "other"
    container.runtime_children = [running, done, outsider]

    assert clan_members(container) == (running, done)
    assert clan_member_counts(container) == ClanStatusCounts(running=1, done=1)
    assert aggregate_clan_status(
        member.status for member in clan_members(container)
    ) == ("RUNNING")


def test_clan_pending_plan_status_uses_review_priority() -> None:
    assert aggregate_clan_status(["PLAN", "TALE"]) == "TALE"
    assert aggregate_clan_status(["TALE", "EPIC"]) == "EPIC"
    assert aggregate_clan_status(["EPIC", "QUESTION"]) == "QUESTION"


def test_apply_clan_container_status_empty_input_uses_fallback_and_clears_source() -> (
    None
):
    container = _agent("research", "TESTED", suffix=None)
    container.is_clan_container = True
    container.status_bucket = "Failed"
    container.monitor_start_status = "TESTING"
    container.monitor_stop_status = "TESTED"
    container.monitor_state = "failed"
    container.gate_execution_active = True
    container.gate_finalize_proc_id = "proc-detach-1"

    apply_clan_container_status(container, [], fallback="RUNNING")

    assert container.status == "RUNNING"
    assert container.status_bucket is None
    assert container.status_display_source is None
    assert container.monitor_start_status is None
    assert container.monitor_stop_status is None
    assert container.monitor_state is None
    assert container.gate_execution_active is False
    assert container.gate_finalize_proc_id is None


def test_clan_queued_outranks_waiting() -> None:
    assert aggregate_clan_status(["QUEUED", "DONE"]) == "QUEUED"
    assert aggregate_clan_status(["QUEUED", "WAITING"]) == "QUEUED"


def test_clan_unread_counts_deduplicate_and_replace_successful_done() -> None:
    container = _agent("research", "FAILED", suffix=None)
    container.is_clan_container = True
    read_done = _agent("research.read", "DONE", suffix="read")
    unread_done = _agent("research.unread", "DONE", suffix="unread")
    unread_failed = _agent("research.failed", "FAILED", suffix="failed")
    wrong_generation = _agent("research.old", "DONE", suffix="old")
    wrong_generation.agent_clan_generation = "old-generation"
    container.runtime_children = [
        read_done,
        unread_done,
        unread_failed,
        unread_done,
        wrong_generation,
    ]

    counts = clan_member_counts(
        container,
        {unread_done.identity, unread_failed.identity, wrong_generation.identity},
    )

    assert clan_members(container) == (
        read_done,
        unread_done,
        unread_failed,
        unread_done,
    )
    assert counts == ClanStatusCounts(failed=1, unread=2, done=1)


def test_clan_queue_count_uses_parallel_agent_session_root() -> None:
    container = _agent("research", "WAITING", suffix=None)
    container.is_clan_container = True
    agent_session = _agent("research.session", "WAITING", suffix="session")
    agent_session.agent_session_parallel = True
    queued = _agent("research.session.phase", "QUEUED", suffix="phase")
    queued.agent_session_parallel = True
    queued.parent_timestamp = agent_session.raw_suffix
    queued.pid = 100
    queued.wait_runners = 9
    queued.slot_requested_at = "2026-07-17T10:00:00Z"
    agent_session.runtime_children = [queued]
    container.runtime_children = [agent_session]

    counts = clan_member_counts(container)

    assert (counts.queued, counts.waiting) == (0, 1)


def test_clan_member_counts_ignores_slot_queued_leaf() -> None:
    leaf = _agent("solo", "WAITING", suffix="solo")
    leaf.agent_clan = None
    leaf.pid = 100
    leaf.wait_runners = 9
    leaf.wait_runners_explicit = True
    leaf.slot_requested_at = "2026-07-17T10:00:00Z"

    assert clan_member_counts(leaf) == ClanStatusCounts()


def test_clan_running_lane_rows_single_shell_lane_represents_itself() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    running = _agent("research.one", "RUNNING", suffix="one")
    container.runtime_children = [running]

    assert clan_running_lane_rows(container) == (running,)


def test_clan_running_lane_rows_agent_session_lane_represents_the_agent_session() -> (
    None
):
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    root = _agent("research.session", "DONE", suffix="root")
    root.agent_name = "session--0"
    root.agent_session = "session"
    root.agent_session_role = "root"
    root.stop_time = datetime(2026, 7, 19, 9, 1, 0)
    coder = _agent("research.session.code", "RUNNING", suffix="coder")
    coder.agent_name = "session--code"
    coder.parent_timestamp = root.raw_suffix
    coder.agent_session = "session"
    coder.agent_session_role = "code"
    root.runtime_children = [coder]
    root.followup_agents = [coder]
    container.runtime_children = [root]

    assert clan_running_lane_rows(container) == (root,)


def test_clan_running_lane_rows_agent_session_lane_counts_a_running_monitor_turn() -> (
    None
):
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    root = _agent("research.session", "DONE", suffix="root")
    root.agent_name = "session--0"
    root.agent_session = "session"
    root.agent_session_role = "root"
    root.stop_time = datetime(2026, 7, 19, 9, 1, 0)
    coder = _agent("research.session.code", "DONE", suffix="coder")
    coder.agent_name = "session--code"
    coder.parent_timestamp = root.raw_suffix
    coder.agent_session = "session"
    coder.agent_session_role = "code"
    coder.stop_time = datetime(2026, 7, 19, 9, 2, 0)
    monitor = _agent("research.session.mon", "MONITORING", suffix="monitor")
    monitor.agent_name = "session--mon"
    monitor.parent_timestamp = coder.raw_suffix
    monitor.agent_session = "session"
    monitor.agent_session_role = "monitor"
    monitor.role_suffix = "--mon"
    monitor.monitor_id = "m-session"
    monitor.monitor_state = "running"
    root.runtime_children = [coder]
    root.followup_agents = [coder]
    coder.runtime_children = [monitor]
    coder.followup_agents = [monitor]
    container.runtime_children = [root]

    assert clan_running_lane_rows(container) == (root,)


def test_clan_running_lane_rows_skips_an_agent_session_lane_whose_shells_have_all_settled() -> (
    None
):
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    root = _agent("research.session", "DONE", suffix="root")
    root.agent_name = "session--0"
    root.agent_session = "session"
    root.agent_session_role = "root"
    root.stop_time = datetime(2026, 7, 19, 9, 1, 0)
    coder = _agent("research.session.code", "DONE", suffix="coder")
    coder.agent_name = "session--code"
    coder.parent_timestamp = root.raw_suffix
    coder.agent_session = "session"
    coder.agent_session_role = "code"
    coder.stop_time = datetime(2026, 7, 19, 9, 2, 0)
    root.runtime_children = [coder]
    root.followup_agents = [coder]
    container.runtime_children = [root]

    assert clan_running_lane_rows(container) == ()


def test_clan_running_lane_rows_skips_settled_waiting_failed_lanes() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    done = _agent("research.done", "DONE", suffix="done")
    waiting = _agent("research.waiting", "WAITING", suffix="waiting")
    failed = _agent("research.failed", "FAILED", suffix="failed")
    container.runtime_children = [done, waiting, failed]

    assert clan_running_lane_rows(container) == ()


def test_clan_running_lane_rows_excludes_other_clan_and_generation() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    running = _agent("research.one", "RUNNING", suffix="one")
    other_clan = _agent("other.one", "RUNNING", suffix="other")
    other_clan.agent_clan = "other"
    wrong_generation = _agent("research.old", "RUNNING", suffix="old")
    wrong_generation.agent_clan_generation = "old-generation"
    container.runtime_children = [running, other_clan, wrong_generation]

    assert clan_running_lane_rows(container) == (running,)


def test_clan_running_lane_rows_returns_empty_for_non_clan_row() -> None:
    leaf = _agent("solo", "RUNNING", suffix="solo")

    assert clan_running_lane_rows(leaf) == ()


def test_clan_lone_stopped_member_returns_none_for_non_clan_row() -> None:
    leaf = _agent("solo", "QUESTION", suffix="solo")

    assert clan_lone_stopped_member(leaf) is None


def test_clan_lone_stopped_member_counts_status_bucket_override() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    member = _agent("research.one", "RUNNING", suffix="one")
    member.status_bucket = "Stopped"
    done = _agent("research.two", "DONE", suffix="two")
    container.runtime_children = [member, done]

    assert clan_lone_stopped_member(container) is member


def test_clan_lone_stopped_member_counts_waiting_input_as_asking() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    member = _agent("research.one", "WAITING INPUT", suffix="one")
    done = _agent("research.two", "DONE", suffix="two")
    container.runtime_children = [member, done]

    assert clan_lone_stopped_member(container) is member


def test_clan_lone_stopped_member_returns_none_for_two_stopped() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    first = _agent("research.one", "QUESTION", suffix="one")
    second = _agent("research.two", "PLAN", suffix="two")
    container.runtime_children = [first, second]

    assert clan_lone_stopped_member(container) is None


def test_clan_lone_stopped_member_deduplicates_identity() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    member = _agent("research.one", "QUESTION", suffix="one")
    container.runtime_children = [member, member]

    assert clan_lone_stopped_member(container) is member


def test_clan_running_members_returns_empty_for_non_clan_row() -> None:
    leaf = _agent("solo", "RUNNING", suffix="solo")

    assert clan_running_members(leaf) == ()


def test_clan_running_members_returns_lone_running() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    running = _agent("research.one", "RUNNING", suffix="one")
    done = _agent("research.two", "DONE", suffix="two")
    container.runtime_children = [running, done]

    assert clan_running_members(container) == (running,)
    assert clan_member_counts(container).running == 1


def test_clan_running_members_treats_starting_as_running() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    starting = _agent("research.one", "STARTING", suffix="one")
    done = _agent("research.two", "DONE", suffix="two")
    container.runtime_children = [starting, done]

    assert clan_running_members(container) == (starting,)
    assert clan_member_counts(container).running == 1


def test_clan_running_members_returns_both_in_clan_members_order() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    first = _agent("research.one", "RUNNING", suffix="one")
    second = _agent("research.two", "STARTING", suffix="two")
    container.runtime_children = [first, second]

    assert clan_running_members(container) == (first, second)
    assert clan_member_counts(container).running == 2


def test_clan_running_members_returns_empty_for_zero_running() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    done = _agent("research.one", "DONE", suffix="one")
    waiting = _agent("research.two", "WAITING", suffix="two")
    failed = _agent("research.three", "FAILED", suffix="three")
    container.runtime_children = [done, waiting, failed]

    assert clan_running_members(container) == ()
    assert clan_member_counts(container).running == 0


def test_clan_running_members_ignores_non_running_alongside_lone_runner() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    running = _agent("research.one", "RUNNING", suffix="one")
    done = _agent("research.two", "DONE", suffix="two")
    waiting = _agent("research.three", "WAITING", suffix="three")
    failed = _agent("research.four", "FAILED", suffix="four")
    container.runtime_children = [running, done, waiting, failed]

    assert clan_running_members(container) == (running,)
    assert clan_member_counts(container).running == 1


def test_clan_running_members_deduplicates_identity() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    member = _agent("research.one", "RUNNING", suffix="one")
    container.runtime_children = [member, member]

    assert clan_running_members(container) == (member,)
    assert clan_member_counts(container).running == 1


def test_clan_running_members_respects_bucket_override() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    member = _agent("research.one", "RUNNING", suffix="one")
    member.status_bucket = "Done"
    container.runtime_children = [member]

    assert clan_running_members(container) == ()
    assert clan_member_counts(container).running == 0


def _failed_clan(statuses: list[str]) -> tuple[Agent, list[Agent]]:
    container = _agent("research", "FAILED", suffix=None)
    container.is_clan_container = True
    members = [
        _agent(f"research.{index}", status, suffix=str(index))
        for index, status in enumerate(statuses)
    ]
    container.runtime_children = members
    return container, members


def test_clan_failed_members_returns_member() -> None:
    container, members = _failed_clan(["FAILED", "DONE", "WAITING"])

    assert clan_failed_members(container) == (members[0],)


def test_clan_failed_members_allows_question_alongside() -> None:
    container, members = _failed_clan(["FAILED", "QUESTION"])

    assert clan_failed_members(container) == (members[0],)


def test_clan_failed_members_respects_bucket_override() -> None:
    container = _agent("research", "FAILED", suffix=None)
    container.is_clan_container = True
    member = _agent("research.one", "DONE", suffix="one")
    member.status_bucket = "Failed"
    done = _agent("research.two", "DONE", suffix="two")
    container.runtime_children = [member, done]

    assert clan_failed_members(container) == (member,)


def test_clan_failed_members_returns_both_in_clan_members_order() -> None:
    container, members = _failed_clan(["FAILED", "FAILED", "DONE"])

    assert clan_failed_members(container) == (members[0], members[1])


def test_clan_failed_members_returned_next_to_running() -> None:
    for running_status in ("RUNNING", "STARTING"):
        container, members = _failed_clan([running_status, "FAILED", "DONE"])

        assert clan_failed_members(container) == (members[1],)


def test_clan_failed_members_returned_next_to_in_flight_done() -> None:
    container = _agent("research", "FAILED", suffix=None)
    container.is_clan_container = True
    failed = _agent("research.one", "FAILED", suffix="one")
    masked = _agent("research.two", "RUNNING", suffix="two")
    masked.status_bucket = "Done"
    container.runtime_children = [failed, masked]
    assert clan_running_lane_rows(container) == (masked,)

    assert clan_failed_members(container) == (failed,)


def test_clan_failed_members_returns_empty_for_non_clan_and_zero_failed() -> None:
    leaf = _agent("solo", "FAILED", suffix="solo")

    assert clan_failed_members(leaf) == ()

    container, _ = _failed_clan(["DONE", "WAITING"])

    assert clan_failed_members(container) == ()


def test_clan_failed_members_deduplicates_identity() -> None:
    container = _agent("research", "FAILED", suffix=None)
    container.is_clan_container = True
    member = _agent("research.one", "FAILED", suffix="one")
    container.runtime_children = [member, member]

    assert clan_failed_members(container) == (member,)


def test_clan_stopped_members_returns_empty_for_non_clan_row() -> None:
    assert clan_stopped_members(_agent("solo", "QUESTION", suffix="solo")) == ()


def test_clan_stopped_members_match_awaiting_count_in_clan_members_order() -> None:
    for statuses, stopped_indexes in (
        (["DONE", "WAITING", "RUNNING", "FAILED"], ()),
        (["DONE", "QUESTION", "WAITING"], (1,)),
        (["RUNNING", "PLAN", "FAILED", "QUESTION"], (1, 3)),
        # The literal STOPPED status is a settled row in the Done bucket.
        (["STOPPED", "QUESTION"], (1,)),
    ):
        container, members = _failed_clan(statuses)

        stopped = clan_stopped_members(container)

        assert stopped == tuple(members[index] for index in stopped_indexes)
        assert len(stopped) == clan_member_counts(container).awaiting


def test_clan_stopped_members_respects_bucket_override() -> None:
    container, (gated, planning) = _failed_clan(["Needs a look", "PLAN"])
    gated.status_bucket = "Stopped"
    planning.status_bucket = "Running"

    assert clan_stopped_members(container) == (gated,)
    assert clan_running_members(container) == (planning,)
    counts = clan_member_counts(container)
    assert (counts.awaiting, counts.running) == (1, 1)


def test_clan_stopped_members_first_identity_occurrence_decides() -> None:
    container, (stopped, _done) = _failed_clan(["QUESTION", "DONE"])
    later_duplicate = _agent("research.0", "RUNNING", suffix="0")
    assert later_duplicate.identity == stopped.identity
    container.runtime_children = [stopped, stopped, later_duplicate]

    assert clan_stopped_members(container) == (stopped,)
    assert clan_running_members(container) == ()
    assert clan_member_counts(container).awaiting == 1


def test_cleanup_cascades_from_container_but_not_from_member() -> None:
    container = _agent("research", "RUNNING", suffix=None)
    container.is_clan_container = True
    one = _agent("research.one", "RUNNING", suffix="one")
    two = _agent("research.two", "WAITING", suffix="two")
    agents = [container, one, two]

    assert clan_members_for_container(container, agents) == [one, two]
    assert clan_members_for_container(one, agents) == []
