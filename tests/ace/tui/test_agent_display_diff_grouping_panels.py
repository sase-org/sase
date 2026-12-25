"""Panel-scoped rebuilds and monitoring-banner grouping refresh paths."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent

from ._agent_display_diff_helpers import (
    _DisplayDiffApp,
    _agent,
    _apply_roster,
    _display_costs,
    _panel_attributions,
    _panel_id,
    _panel_rows,
    _rebuild_scope,
    _widget_sel,
    by_status_app,
)


def _watching(agent: Agent) -> Agent:
    """The same row, now only waiting on a live monitor labelled ``RUNNING``.

    The label keeps the status word and bucket identical, so nothing but the
    monitor fields says the row left the running count.
    """
    return replace(
        agent,
        status="RUNNING",
        monitor_start_status="RUNNING",
        monitor_stop_status="CHECKED",
        monitor_state="running",
    )


def _banner_text(app: _DisplayDiffApp, key: str | None = None) -> str:
    widget = app._widgets[_widget_sel(key)]
    return "\n".join(
        str(widget.get_option_at_index(row).prompt)
        for row in sorted(widget._group_at_row)
    )


def test_a_bucket_move_in_one_panel_leaves_a_sibling_with_no_change_alone(
    monkeypatch: Any,
) -> None:
    apple = _agent("apple-one", tribe="apple", suffix="a1")
    apple_two = _agent("apple-two", tribe="apple", suffix="a2")
    banana = _agent("banana-one", tribe="banana", suffix="b1")
    app = by_status_app([apple, apple_two, banana], monkeypatch)
    apple_widget = app._widgets[_widget_sel("apple")]
    banana_widget = app._widgets[_widget_sel("banana")]
    apple_repaints = apple_widget.update_list_calls
    banana_repaints = banana_widget.update_list_calls
    banana_rows = banana_widget.option_count

    _apply_roster(
        app,
        [apple, apple_two, banana],
        [replace(apple, status="DONE"), apple_two, banana],
    )

    assert app.full_rebuilds == 0
    assert apple_widget.update_list_calls == apple_repaints + 1
    assert banana_widget.update_list_calls == banana_repaints
    assert banana_widget.option_count == banana_rows
    assert _panel_attributions(app) == [
        (_panel_id("apple"), "status_membership_change")
    ]
    costs = _display_costs(app)
    assert "display_panel_rebuild" in costs
    assert "display_full_rebuild" not in costs


def test_a_bucket_move_beside_a_cosmetic_change_patches_the_sibling_in_place(
    monkeypatch: Any,
) -> None:
    apple = _agent("apple-one", tribe="apple", suffix="a1")
    banana = _agent("banana-one", tribe="banana", suffix="b1")
    app = by_status_app([apple, banana], monkeypatch)
    banana_widget = app._widgets[_widget_sel("banana")]
    banana_repaints = banana_widget.update_list_calls

    _apply_roster(
        app,
        [apple, banana],
        [replace(apple, status="DONE"), replace(banana, activity="still going")],
    )

    # Before scoping, the whole-roster rebuild repainted the sibling whose row
    # only changed cosmetically; now that row is patched in place.
    assert banana_widget.update_list_calls == banana_repaints
    assert banana_widget._agents[0].activity == "still going"
    costs = _display_costs(app)
    assert "row_patch" in costs
    assert "display_full_rebuild" not in costs
    assert _panel_attributions(app) == [
        (_panel_id("apple"), "status_membership_change")
    ]


def test_a_new_status_bucket_in_one_panel_does_not_name_its_siblings(
    monkeypatch: Any,
) -> None:
    apple = _agent("apple-one", tribe="apple", suffix="a1")
    banana = _agent("banana-one", tribe="banana", suffix="b1")
    arrival = _agent("apple-two", tribe="apple", suffix="a2", status="DONE")
    app = by_status_app([apple, banana], monkeypatch)
    banana_widget = app._widgets[_widget_sel("banana")]
    banana_repaints = banana_widget.update_list_calls

    _apply_roster(app, [apple, banana], [apple, arrival, banana])

    assert banana_widget.update_list_calls == banana_repaints
    assert _panel_rows(app, "apple") == [apple.identity, arrival.identity]
    assert _panel_attributions(app) == [
        (_panel_id("apple"), "status_membership_change")
    ]
    assert "display_full_rebuild" not in _display_costs(app)


def test_a_bucket_move_in_each_of_two_panels_names_both(monkeypatch: Any) -> None:
    apple = _agent("apple-one", tribe="apple", suffix="a1")
    banana = _agent("banana-one", tribe="banana", suffix="b1")
    cherry = _agent("cherry-one", tribe="cherry", suffix="c1")
    app = by_status_app([apple, banana, cherry], monkeypatch)
    cherry_widget = app._widgets[_widget_sel("cherry")]
    cherry_repaints = cherry_widget.update_list_calls

    _apply_roster(
        app,
        [apple, banana, cherry],
        [replace(apple, status="DONE"), replace(banana, status="FAILED"), cherry],
    )

    assert cherry_widget.update_list_calls == cherry_repaints
    assert _panel_attributions(app) == [
        (_panel_id("apple"), "status_membership_change"),
        (_panel_id("banana"), "status_membership_change"),
    ]


def test_a_removal_that_drops_a_bucket_rebuilds_only_the_panel_that_lost_it(
    monkeypatch: Any,
) -> None:
    running = _agent("apple-one", tribe="apple", suffix="a1")
    done = _agent("apple-two", tribe="apple", suffix="a2", status="DONE")
    banana = _agent("banana-one", tribe="banana", suffix="b1")
    app = by_status_app([running, done, banana], monkeypatch)
    apple_widget = app._widgets[_widget_sel("apple")]
    banana_widget = app._widgets[_widget_sel("banana")]
    apple_repaints = apple_widget.update_list_calls
    banana_repaints = banana_widget.update_list_calls

    _apply_roster(app, [running, done, banana], [running, banana])

    # The Done bucket's banner disappears, so the panel is rebuilt from its new
    # slice rather than having its rows removed in place.
    assert app.full_rebuilds == 0
    assert apple_widget.update_list_calls == apple_repaints + 1
    assert banana_widget.update_list_calls == banana_repaints
    assert _panel_rows(app, "apple") == [running.identity]
    assert _panel_attributions(app) == [
        (_panel_id("apple"), "status_membership_change")
    ]
    assert "row_remove" not in _display_costs(app)


def test_a_removal_that_keeps_every_bucket_still_removes_rows_in_place(
    monkeypatch: Any,
) -> None:
    one = _agent("apple-one", tribe="apple", suffix="a1")
    two = _agent("apple-two", tribe="apple", suffix="a2")
    banana = _agent("banana-one", tribe="banana", suffix="b1")
    app = by_status_app([one, two, banana], monkeypatch)
    apple_widget = app._widgets[_widget_sel("apple")]
    repaints = apple_widget.update_list_calls

    _apply_roster(app, [one, two, banana], [one, banana])

    assert apple_widget.update_list_calls == repaints
    assert _panel_rows(app, "apple") == [one.identity]
    assert _panel_attributions(app) == []
    assert "row_remove" in _display_costs(app)


def test_by_status_attribution_is_skipped_for_other_grouping_modes() -> None:
    apple = _agent("apple-one", tribe="apple", suffix="a1")

    moved = _rebuild_scope([apple], [replace(apple, status="DONE")], by_status=False)
    by_status = _rebuild_scope([apple], [replace(apple, status="DONE")], by_status=True)

    assert moved.reasons == ()
    assert by_status.reasons == (("apple", "status_membership_change"),)


def test_a_starting_node_becoming_rendered_is_an_arrival_not_a_bucket_move() -> None:
    apple = _agent("apple-one", tribe="apple", suffix="a1")
    starting = _agent("apple-two", tribe="apple", suffix="a2", status="STARTING")

    scope = _rebuild_scope(
        [apple, starting], [apple, replace(starting, status="RUNNING")], by_status=True
    )

    assert scope.reasons == ()


def test_removed_identities_in_a_rebuilt_panel_need_no_in_place_removal() -> None:
    running = _agent("apple-one", tribe="apple", suffix="a1")
    done = _agent("apple-two", tribe="apple", suffix="a2", status="DONE")
    banana = _agent("banana-one", tribe="banana", suffix="b1")
    banana_two = _agent("banana-two", tribe="banana", suffix="b2")

    scope = _rebuild_scope(
        [running, done, banana, banana_two], [running, banana], by_status=True
    )

    assert scope.keys == {"apple"}
    assert scope.rebuilt_removals == {done.identity}


def test_standard_monitoring_change_repaints_only_its_panels_banner(
    monkeypatch: Any,
) -> None:
    first = _agent("alpha", tribe=None, suffix="1")
    second = _agent("beta", tribe=None, suffix="2")
    other = _agent("gamma", tribe="epic", suffix="3")
    app = _DisplayDiffApp([first, second, other], monkeypatch)
    assert "2 agents · 2 running" in _banner_text(app)
    app._agents_refresh_trace_records.clear()
    epic_calls = app._widgets[_widget_sel("epic")].update_list_calls

    _apply_roster(app, [first, second, other], [first, _watching(second), other])

    assert "2 agents · 1 running · 1 monitoring" in _banner_text(app)
    assert _panel_attributions(app) == [(_panel_id(None), "running_split_change")]
    assert app.full_rebuilds == 0
    assert app._widgets[_widget_sel("epic")].update_list_calls == epic_calls


def test_folded_mixed_clan_change_repaints_the_banner_under_a_stable_status(
    monkeypatch: Any,
) -> None:
    def clan(*, watching: bool) -> Agent:
        members = [
            _agent(f"research.{name}", tribe=None, suffix=name)
            for name in ("one", "two", "three")
        ]
        for member in members:
            member.agent_clan = "research"
            member.agent_clan_generation = "20260718120000"
        if watching:
            members[2] = _watching(members[2])
        return project_clan_tree(members)[0]

    for build in (_DisplayDiffApp, by_status_app):
        before, after = clan(watching=False), clan(watching=True)
        assert before.status == after.status == "RUNNING"
        app = build([before], monkeypatch)
        assert "3 running" in _banner_text(app)

        _apply_roster(app, [before], [after])

        assert "2 running · 1 monitoring" in _banner_text(app)
        assert app.full_rebuilds == 0


def test_monitoring_row_badge_only_change_stays_on_the_patch_path(
    monkeypatch: Any,
) -> None:
    before = _watching(_agent("alpha", tribe=None, suffix="1"))
    app = _DisplayDiffApp([before], monkeypatch)
    app._agents_refresh_trace_records.clear()

    _apply_roster(app, [before], [replace(before, activity="still watching")])

    assert _panel_attributions(app) == []
    assert "row_patch" in _display_costs(app)
    assert app.full_rebuilds == 0
