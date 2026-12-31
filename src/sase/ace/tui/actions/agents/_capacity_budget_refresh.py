"""Repaint what a capacity refresh changes beyond the rows it patches in place.

That is multiplier budgets (``c0.6x=12``) under a new machine limit, and the open
detail's ``Queue:`` field and ladder.

Import this at the point of use: nothing here is needed for the TUI's first paint.
"""

from __future__ import annotations

import logging
from typing import Any

from ...models.agent import Agent, wait_display_agent

log = logging.getLogger(__name__)


def refresh_changed_budget_units(app: Any, unpatched_rows: list[Agent]) -> None:
    """Follow a new machine limit where in-place row patches do not reach.

    A wider badge can make a row patch decline, and then its panel needs a
    rebuild. The open detail shows the same units and repaints once, debounced.
    """
    unpatched = {row.identity for row in unpatched_rows if _shows_budget_units(row)}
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
    refresh_detail = getattr(app, "_refresh_agent_focus_detail", None)
    if callable(refresh_detail):
        refresh_detail(render_immediate=False)


def _shows_budget_units(row: Agent) -> bool:
    """Return whether *row* can draw a multiplier's units."""
    if row.is_clan_container:
        return True
    return wait_display_agent(row).queue_capacity_multiplier is not None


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
