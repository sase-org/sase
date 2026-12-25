"""Shared helpers for bead-stop inspection tests.

Public helpers used by more than one split module live here under public
names so no new module imports a ``_``-prefixed name from another new
module.
"""

from __future__ import annotations

from typing import Any

from sase.agent.bead_stop import BeadAgent, BeadAgentsReport, inspect_bead_agents
from tests._bead_cancel_helpers import PROJECT

__all__ = [
    "look",
    "only",
]


def look(*bead_ids: str, **options: Any) -> BeadAgentsReport:
    return inspect_bead_agents(PROJECT, bead_ids, **options)


def only(report: BeadAgentsReport) -> BeadAgent:
    [agent] = report.agents
    return agent
