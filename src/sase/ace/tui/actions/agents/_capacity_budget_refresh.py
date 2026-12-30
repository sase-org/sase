"""Repaint multiplier budgets (``c0.6x=12``) after the machine limit changes.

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
