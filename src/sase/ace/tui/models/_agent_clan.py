"""Pure status/count aggregation for rootless agent clans."""

from __future__ import annotations

from ._agent_clan_members import (
    ClanStatusCounts,
    clan_failed_members,
    clan_lone_stopped_member,
    clan_member_counts,
    clan_members,
    clan_monitoring_members,
    clan_project_labels,
    clan_running_lane_rows,
    clan_running_members,
    clan_stopped_members,
)
from ._agent_clan_status import (
    aggregate_clan_status,
    apply_clan_container_status,
    clan_member_status_priority,
    status_display_agent,
)
from ._agent_clan_summary import (
    agent_status_projections,
    agent_summary_status_counts,
    sase_agent_status_counts,
)

__all__ = [
    "ClanStatusCounts",
    "sase_agent_status_counts",
    "agent_status_projections",
    "agent_summary_status_counts",
    "aggregate_clan_status",
    "apply_clan_container_status",
    "clan_failed_members",
    "clan_lone_stopped_member",
    "clan_monitoring_members",
    "clan_running_lane_rows",
    "clan_running_members",
    "clan_stopped_members",
    "clan_member_status_priority",
    "clan_member_counts",
    "clan_members",
    "clan_project_labels",
    "status_display_agent",
]
