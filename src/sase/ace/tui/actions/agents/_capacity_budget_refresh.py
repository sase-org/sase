"""Repaint what a capacity refresh changes beyond the rows it patches in place.

That is multiplier budgets (``c12*``) under a new machine limit, session and clan rows
that show a folded turn's budget, and the open detail's ``Queue:`` field and ladder.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from rich.text import Text

from ...models._agent_clan import clan_members
from ...models._queue_budget import row_queue_budget
from ...models._row_urgency import shows_queue_budget
from ...models.agent import Agent, wait_display_agent
from ...models.agent_session_members import (
    concrete_agent_session_turn_rows,
    is_sequential_agent_session_container,
)
from ...widgets._clan_queue_budget import clan_queue_budget
from ...widgets._queue_weight_badge import append_agent_queue_badges

log = logging.getLogger(__name__)


def refresh_changed_budget_units(
    app: Any, unpatched_rows: list[Agent], budgets: DrawnBudgets | None = None
) -> None:
    """Follow a new machine limit where in-place row patches do not reach.

    A wider badge can make a row patch decline, and then its panel needs a
    rebuild. The open detail shows the same units and repaints once, debounced.
    """
    changed = budgets.changed_rows() if budgets is not None else {}
    _rebuild_unpatched_panels(
        app,
        [
            row
            for row in unpatched_rows
            if id(row) in changed or _shows_budget_units(row)
        ],
    )
    refresh_detail = getattr(app, "_refresh_agent_focus_detail", None)
    if callable(refresh_detail):
        refresh_detail(render_immediate=False)


def _rebuild_unpatched_panels(app: Any, rows: list[Agent]) -> None:
    """Rebuild only the panels that hold *rows*, whose own patches declined."""
    unpatched = {row.identity for row in rows}
    index_factory = getattr(app, "_agent_panel_index", None)
    rebuild = getattr(app, "_refresh_affected_panel_widgets", None)
    if unpatched and callable(index_factory) and callable(rebuild):
        try:
            affected_keys = {
                key
                for key, row in zip(
                    index_factory().keys_per_agent,
                    getattr(app, "_agents", ()),
                    strict=False,
                )
                if row.identity in unpatched
            }
            if affected_keys:
                rebuild(affected_keys)
        except Exception:
            log.debug("capacity panel rebuild failed", exc_info=True)


class DrawnBudgets:
    """The budgets drawn before a report lands, to find the rows that it changes.

    A session follows its current turn. When another one takes over at the same
    charge, the session's own fields, and those of its clan, can all stay the same.
    """

    def __init__(self, app: Any) -> None:
        self._app = app
        self._before = {
            row.identity: _drawn_budget(row)
            for row in getattr(app, "_agents", ())
            if any(map(shows_queue_budget, _budget_sources(row)))
        }

    def changed_rows(self) -> dict[int, Agent]:
        """Return the visible rows that now draw another budget, keyed by ``id``."""
        return {
            id(row): row
            for row in getattr(self._app, "_agents", ())
            if row.identity in self._before
            and _drawn_budget(row) != self._before[row.identity]
        }

    def rebuild_unpatched(self, unpatched_rows: list[Agent]) -> None:
        """Rebuild the panels of changed rows whose wider badge declined a patch."""
        changed = self.changed_rows()
        _rebuild_unpatched_panels(
            self._app, [row for row in unpatched_rows if id(row) in changed]
        )


def _drawn_budget(row: Agent) -> str:
    if row.is_clan_container:
        badge = clan_queue_budget(row).badge
        return "" if badge is None else badge.plain
    text = Text()
    append_agent_queue_badges(text, row)
    return text.plain


def _budget_sources(row: Agent) -> Iterable[Agent]:
    """Yield every row whose budget *row* could show."""
    if row.is_clan_container:
        for member in clan_members(row):
            yield from _budget_sources(member)
        return
    yield row
    yield wait_display_agent(row)
    if is_sequential_agent_session_container(row):
        yield from concrete_agent_session_turn_rows(row)


def _has_multiplier(row: Agent) -> bool:
    return (
        row.queue_capacity_multiplier is not None
        or row_queue_budget(row)[1] is not None
    )


def _shows_budget_units(row: Agent) -> bool:
    """Return whether *row* can draw a multiplier's units."""
    return row.is_clan_container or any(map(_has_multiplier, _budget_sources(row)))


def remember_queue_detail(app: Any) -> None:
    """Keep what the open detail says about the queue, until it is compared.

    A report installs its ladder before the rows follow, so the first note after the
    last comparison is the one that matches the screen. A note about a row that is no
    longer selected is replaced: moving to another row painted it fresh.
    """
    agent = _selected_row(app)
    if agent is None:
        app._agents_queue_detail_seen = None
        return
    seen = getattr(app, "_agents_queue_detail_seen", None)
    if seen is None or seen[0] != agent.identity:
        app._agents_queue_detail_seen = _queue_detail(app, agent)


def refresh_changed_queue_detail(app: Any, *, already_refreshed: bool = False) -> None:
    """Repaint the open detail, debounced, when its queue text or ladder changed."""
    seen = getattr(app, "_agents_queue_detail_seen", None)
    app._agents_queue_detail_seen = None
    agent = _selected_row(app)
    if already_refreshed or seen is None or agent is None:
        return
    if seen[0] != agent.identity or seen == _queue_detail(app, agent):
        return
    refresh_detail = getattr(app, "_refresh_agent_focus_detail", None)
    if callable(refresh_detail):
        refresh_detail(render_immediate=False)


def _queue_detail(app: Any, agent: Agent) -> tuple[Any, ...]:
    from ...widgets.prompt_panel._queue_detail_signature import queue_detail_signature

    return (
        agent.identity,
        queue_detail_signature(agent, getattr(app, "_agent_runner_capacity", None)),
    )


def _selected_row(app: Any) -> Agent | None:
    if getattr(app, "current_tab", None) != "agents":
        return None
    rows = getattr(app, "_agents", ())
    index = getattr(app, "current_idx", -1)
    return rows[index] if 0 <= index < len(rows) else None
