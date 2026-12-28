"""Clan fixtures shared by Agents-tab PNG visual snapshot tests.

Fixture implementations live in focused membership, status, and tree modules.
"""

from tests.ace.tui.visual._ace_agents_png_snapshot_clan_membership_fixtures import (
    epic_clan_agents,
    multi_project_clan_agents,
    task_swarm_clan_agents,
    wave_clan_agents,
)
from tests.ace.tui.visual._ace_agents_png_snapshot_clan_status_fixtures import (
    clan_queue_budget_agents,
    failed_clan_incident_agents,
    queued_clan_agents,
    running_and_monitoring_agents,
    running_clan_runtime_agents,
)
from tests.ace.tui.visual._ace_agents_png_snapshot_clan_tree_fixtures import (
    clan_tree_agents,
    decorate_clan_panel_sections,
)

__all__ = [
    "clan_queue_budget_agents",
    "clan_tree_agents",
    "decorate_clan_panel_sections",
    "epic_clan_agents",
    "failed_clan_incident_agents",
    "multi_project_clan_agents",
    "queued_clan_agents",
    "running_and_monitoring_agents",
    "running_clan_runtime_agents",
    "task_swarm_clan_agents",
    "wave_clan_agents",
]
