"""Cache-key builder for agent-list group banner rows."""

from typing import Any, Literal

from ..models.agent import Agent
from ..models.agent_groups import GroupingMode, GroupRow

BannerMarkState = Literal["none", "partial", "all"]


def banner_render_key(
    group: GroupRow,
    agents: list[Agent],
    *,
    width: int,
    sequence: int,
    selectable: bool,
    mode: GroupingMode,
    tier_styles: tuple[str, ...],
    hint_char: str | None,
    mark_state: BannerMarkState = "none",
) -> tuple[Any, ...]:
    """Stable cache key for :func:`format_banner_option`.

    The chip portion of a banner reflects the agent set's status
    distribution, so the key folds in each group agent's identity, status,
    bucket, and monitor state: a row can move between running and monitoring
    without changing its status word or bucket. ``width`` and ``sequence`` are part
    of the key because they affect the rendered Option directly.
    """
    member_sig = tuple(
        (
            a.identity,
            a.status,
            a.status_bucket,
            a.monitor_state,
            a.monitor_start_status,
            a.monitor_stop_status,
            a.fleet_host_running_count,
            a.fleet_host_total_count,
            a.fleet_host_waiting_count,
            a.fleet_host_failed_count,
            a.fleet_host_done_count,
            a.fleet_host_unknown_count,
            a.fleet_host_status,
            a.fleet_host_feed_error,
            a.fleet_freshness,
            a.fleet_host_cache_age_seconds,
            a.hidden,
            a.is_workflow_child,
            a.is_clan_container,
            a.tree_parent_key,
            a.tree_depth,
            tuple(
                (
                    child.identity,
                    child.status,
                    child.status_bucket,
                    child.monitor_state,
                    child.monitor_start_status,
                    child.monitor_stop_status,
                )
                for child in a.runtime_children
            ),
        )
        for a in agents
    )
    return (
        group.group_key,
        group.level,
        bool(group.is_collapsed),
        bool(group.has_child_groups),
        width,
        sequence,
        selectable,
        mode,
        tier_styles,
        hint_char,
        mark_state,
        member_sig,
    )
