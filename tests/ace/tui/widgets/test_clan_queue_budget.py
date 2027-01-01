"""Queue budget agreement between direct member rows, clan rows and CLAN cards."""

from __future__ import annotations

from dataclasses import replace

import pytest

from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.widgets._agent_list_render_agent import format_agent_option
from sase.ace.tui.widgets._clan_queue_budget import ClanQueueBudget, clan_queue_budget
from sase.ace.tui.widgets._queue_weight_badge import (
    QueueBudgetBadge,
    agent_queue_budget_badge,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_clan import build_clan_detail_text
from tests.ace.tui.models._agent_tree_clan_status_helpers import (
    make_base_agent,
    style_at,
)


def _member(name: str, capacity: int | None, status: str = "RUNNING") -> Agent:
    member = make_base_agent(f"research.{name}", name, status=status)
    member.project_display_name = "demo"
    member.queue_capacity = capacity
    member.queue_capacity_explicit = capacity is not None
    member.runner_effective_limit = 8
    return member


def _clan(*members: Agent) -> Agent:
    container = project_clan_tree(list(members))[0]
    assert container.is_clan_container
    return container


@pytest.mark.parametrize(
    ("capacity", "multiplier", "label", "units", "description", "gold"),
    [
        (5, None, "5", None, "own limit 5 per member", False),
        (0, None, "0", None, "own limit 0 per member", False),
        (
            None,
            1.5,
            "1.5x",
            12.0,
            "own limit 12* per member",
            True,
        ),
        (None, 0.5, "0.5x", 4.0, "own limit 4* per member", False),
        (None, 0.625, "5/8", 5.0, "own limit 5* per member", False),
    ],
)
def test_uniform_clan_matches_member_rows_and_card(
    capacity: int | None,
    multiplier: float | None,
    label: str,
    units: float | None,
    description: str,
    gold: bool,
) -> None:
    members = [_member("one", capacity), _member("two", capacity)]
    for member in members:
        member.queue_capacity_multiplier = multiplier
    clan = _clan(*members)
    budget = clan_queue_budget(clan)
    assert budget.counts == ((label, 2),)
    assert budget.badge == QueueBudgetBadge(label, gold, units)
    plain = budget.badge.plain
    for member in members:
        assert agent_queue_budget_badge(member) == budget.badge
    for row in [clan, *members]:
        left = format_agent_option(row, 0, is_selected=False)[0]
        assert f"{plain} (RUNNING)" in left.plain
        start = left.plain.index(plain)
        assert style_at(left, start) == "dim"
        assert style_at(left, start + 1) == ("#FFD700" if gold else "#87AFD7")
    card = build_clan_detail_text(clan).plain.splitlines()
    status = next(i for i, line in enumerate(card) if line.startswith("Status:"))
    assert card[status + 1] == f"Queue: {description}"
    equation = f"{units:g}* = {label} of the machine limit 8" if units else ""
    assert (card[status + 2] == f"       {equation}") is bool(units)


def test_counts_use_first_identity_and_merge_colors_by_label() -> None:
    first = _member("one", 5)
    second = _member("two", 5)
    second.runner_effective_limit = 4
    clan = _clan(first, second)
    clan.runtime_children.append(replace(first, queue_capacity=9))
    budget = clan_queue_budget(clan)
    assert budget.counts == (("5", 2),)
    assert budget.badge == QueueBudgetBadge("5", True)
    assert clan_queue_budget(first) == ClanQueueBudget()


def test_mixed_budget_sorts_by_count_then_label_with_unset_last() -> None:
    members = [
        _member(str(index), capacity)
        for index, capacity in enumerate([9, None, 5, 3, None, 5, None])
    ]
    clan = _clan(*members)
    assert clan_queue_budget(clan).badge == QueueBudgetBadge("*", True)
    left = format_agent_option(clan, 0, is_selected=False)[0]
    assert "demo c* (RUNNING)" in left.plain
    assert style_at(left, left.plain.index("*")) == "#FFD700"
    assert (
        "Queue: own limits vary: 5 ×2 · 3 ×1 · 9 ×1 · not set ×3\n"
        in build_clan_detail_text(clan).plain
    )


def test_mixed_integer_and_multiplier_or_unset() -> None:
    other = _member("two", None)
    clan = _clan(_member("one", 5), other)
    assert clan_queue_budget(clan).badge == QueueBudgetBadge("*", False)
    other.queue_capacity_multiplier = 1.5
    assert clan_queue_budget(clan).badge == QueueBudgetBadge("*", True)
    assert (
        "Queue: own limits vary: 12* ×1 · 5 ×1\n"
        "       12* = 1.5x of the machine limit 8\n"
    ) in build_clan_detail_text(clan).plain


def test_empty_or_unbudgeted_clan_has_no_badge_or_queue_field() -> None:
    clan = _clan(_member("one", None), _member("two", None))
    assert clan_queue_budget(clan).badge is None
    assert "demo (RUNNING)" in format_agent_option(clan, 0, is_selected=False)[0].plain
    assert "Queue:" not in build_clan_detail_text(clan).plain
    clan.runtime_children.clear()
    assert clan_queue_budget(clan).badge is None


def test_session_counts_once_using_queued_turn_budget_and_rank() -> None:
    root = _member("session", 3, "QUEUED")
    turn = make_base_agent(
        "research.session--code",
        "turn",
        status="QUEUED",
        parent_timestamp=root.raw_suffix,
        clan=None,
        generation=None,
    )
    turn.wait_runners = 5
    turn.wait_runners_explicit = True
    turn.runner_slot_queue_position = 2
    turn.runner_slot_queue_size = 3
    root.wait_display_source = turn
    root.runtime_children.append(turn)
    clan = _clan(root, turn)
    assert clan_queue_budget(clan).counts == (("5", 1),)
    assert (
        "demo c5 (QUEUED #2/3)"
        in format_agent_option(clan, 0, is_selected=False)[0].plain
    )
    assert agent_queue_budget_badge(turn) == QueueBudgetBadge("5", False)
    turn.agent_session_parallel = True
    turn.queue_capacity = 7
    assert agent_queue_budget_badge(turn) == QueueBudgetBadge("7", False)


@pytest.mark.parametrize("finished", ["DONE", "FAILED"])
def test_unfinished_member_without_budget_still_excludes_terminal(
    finished: str,
) -> None:
    waiter = _member("retry", 9, "WAITING")
    clan = _clan(_member("old", 5, finished), waiter)
    assert clan_queue_budget(clan).badge == QueueBudgetBadge("9", True)
    assert (
        "Queue: own limit 9 per member (unfinished only)"
        in build_clan_detail_text(clan).plain
    )
    waiter.queue_capacity_explicit = False
    assert clan_queue_budget(clan).badge is None
    assert "Queue:" not in build_clan_detail_text(clan).plain
    assert "demo (" in format_agent_option(clan, 0, is_selected=False)[0].plain


def test_stopped_member_still_counts_beside_queued_member() -> None:
    clan = _clan(_member("pause", 5, "QUESTION"), _member("retry", 9, "QUEUED"))
    assert clan_queue_budget(clan).counts == (("5", 1), ("9", 1))
    assert "unfinished only" not in build_clan_detail_text(clan).plain


def test_all_terminal_clan_counts_every_member() -> None:
    failed = _member("two", 5, "FAILED")
    clan = _clan(_member("one", 5, "DONE"), failed)
    assert clan_queue_budget(clan).counts == (("5", 2),)
    failed.queue_capacity = 9
    assert clan_queue_budget(clan).badge == QueueBudgetBadge("*", True)
    assert "unfinished only" not in build_clan_detail_text(clan).plain


def test_charge_stays_after_clan_counts_and_off_budgeted_agent_row() -> None:
    member = _member("one", 5)
    clan = _clan(member)
    for row in (clan, member):
        row.capacity_state = "holding"
        row.capacity_charged = 1.0
    left = format_agent_option(clan, 0, is_selected=False)[0]
    assert "demo c5 (RUNNING) [R1] ▰1" in left.plain
    member_left = format_agent_option(member, 1, is_selected=False)[0]
    assert "c5 (RUNNING)" in member_left.plain and "▰" not in member_left.plain
    member.project_display_name = None
    member.project_file = ""
    assert format_agent_option(clan, 0, is_selected=False)[0].plain.startswith("c5 (")
    marked = format_agent_option(clan, 0, is_selected=False, is_marked=True)[0]
    assert " c5 (" in marked.plain and "  c5" not in marked.plain


@pytest.mark.parametrize(
    ("limits", "badge", "description"),
    [
        (
            (20, None),
            "c12*",
            "own limit 12* per member\n       12* = 0.6x of the machine limit 20",
        ),
        ((20, 10), "c?", "own limit 0.6x of the machine limit per member"),
        ((None, None), "c?", "own limit 0.6x of the machine limit per member"),
    ],
)
def test_units_need_agreement_but_never_split_the_label(
    limits: tuple[float | None, float | None], badge: str, description: str
) -> None:
    members = [_member("one", None), _member("two", None)]
    for member, limit in zip(members, limits, strict=True):
        member.queue_capacity_multiplier = 0.6
        member.runner_effective_limit = limit
    clan = _clan(*members)
    budget = clan_queue_budget(clan)
    assert budget.counts == (("0.6x", 2),)
    assert budget.badge is not None and budget.badge.plain == badge
    assert f"Queue: {description}\n" in build_clan_detail_text(clan).plain


def test_mixed_breakdown_names_units_while_the_badge_stays_pooled() -> None:
    members = [_member("one", None), _member("two", None), _member("three", 3)]
    for member in members:
        member.runner_effective_limit = 20
    for member in members[:2]:
        member.queue_capacity_multiplier = 0.6
    clan = _clan(*members)
    badge = clan_queue_budget(clan).badge
    assert badge is not None and badge.plain == "c*"
    assert (
        "Queue: own limits vary: 12* ×2 · 3 ×1\n"
        "       12* = 0.6x of the machine limit 20\n"
        in build_clan_detail_text(clan).plain
    )


def test_fraction_clan_with_different_limits_describes_a_share() -> None:
    members = [_member("one", None), _member("two", None)]
    for member, limit in zip(members, (20, 32), strict=True):
        member.queue_capacity_multiplier = 0.625
        member.runner_effective_limit = limit
    card = build_clan_detail_text(_clan(*members)).plain
    assert "Queue: own limit 5/8 of the machine limit per member" in card


def _shares(*budgets: tuple[float | None, float | None]) -> Agent:
    """Return a clan of (share, machine limit) members; no share means a fixed 3."""
    members = []
    for index, (share, limit) in enumerate(budgets):
        member = _member(str(index), 3 if share is None else None)
        member.queue_capacity_multiplier = share
        member.runner_effective_limit = limit
        members.append(member)
    return _clan(*members)


@pytest.mark.parametrize(
    ("budgets", "lines"),
    [
        (
            ((0.6, 20), (0.6, 20), (0.25, 20), (None, 20)),
            [
                "Queue: own limits vary: 12* ×2 · 5* ×1 · 3 ×1",
                "       12* = 0.6x · 5* = 0.25x of the machine limit 20",
            ],
        ),
        (
            ((0.6, 20), (0.6, 20), (0.25, 32)),
            [
                "Queue: own limits vary: 12* ×2 · 8* ×1",
                "       12* = 0.6x of the machine limit 20"
                " · 8* = 0.25x of the machine limit 32",
            ],
        ),
        (
            ((0.6, None), (0.6, None), (None, 20)),
            ["Queue: own limits vary: 0.6x of the machine limit ×2 · 3 ×1"],
        ),
        # Two machine limits can round to one product, which still explains nothing.
        (
            ((0.001, 32), (0.001, 33)),
            ["Queue: own limit 1/1000 of the machine limit per member"],
        ),
        (
            ((1 / 999, 32), (1 / 1000, 32)),
            [
                "Queue: own limits vary: 1* ×1 · 1* ×1",
                "       1* = 1/1000 · 1* = 1/999 of the machine limit 32",
            ],
        ),
    ],
)
def test_the_card_explains_each_known_share_in_the_order_of_the_counts(
    budgets: tuple[tuple[float | None, float | None], ...], lines: list[str]
) -> None:
    card = build_clan_detail_text(_shares(*budgets)).plain.splitlines()
    start = next(i for i, line in enumerate(card) if line.startswith("Queue:"))
    assert card[start : start + len(lines)] == lines
    assert not card[start + len(lines)].startswith("       ")


def test_a_queued_sessions_turn_supplies_the_machine_limit() -> None:
    session = _shares((0.75, None)).runtime_children[0]
    turn = make_base_agent(
        "research.0--code", "turn", status="QUEUED", clan=None, generation=None
    )
    turn.queue_capacity_multiplier = 0.5
    turn.runner_effective_limit = 32.0
    session.status = "QUEUED"
    session.wait_display_source = turn
    badge = clan_queue_budget(_clan(session)).badge
    assert badge is not None and badge.plain == "c16*"


def test_a_remote_clan_never_borrows_this_machines_limit() -> None:
    clan = _shares((0.6, 20), (0.6, 20))
    clan.fleet_origin_alias = "apollo"
    badge = clan_queue_budget(clan).badge
    assert badge is not None and badge.plain == "c?"
