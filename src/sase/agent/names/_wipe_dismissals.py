"""Take a wipe's own dismissals out of the artifact index.

An identity is hidden when the dismissed-agents file or a dismissed bundle
names it. Only one that is proven gone from both goes into the small update.
Anything less certain is left to a full sync from the sources.
"""

from __future__ import annotations

import logging

from sase.agent.names._wipe_plan import WipePlan
from sase.core import agent_artifact_index_lifecycle as _lifecycle
from sase.core.agent_types import AgentType

DismissedIdentity = tuple[AgentType, str, str | None]

log = logging.getLogger(__name__)


def hidden_bundle_identities(suffixes: set[str]) -> set[DismissedIdentity] | None:
    """Return what the bundle index hides for *suffixes*, or ``None`` if unknown."""
    from sase.ace.dismissed_agents import (
        dismissed_bundle_index_signature,
        dismissed_bundles_dir,
    )
    from sase.ace.dismissed_bundle_index import query_summaries

    if not suffixes or dismissed_bundle_index_signature() is None:
        # Without an index no bundle was projected from it. The small update
        # then has no verified starting table and runs the full sync itself.
        return set()
    rows = query_summaries(dismissed_bundles_dir(), suffixes=suffixes)
    if rows is None:
        return None
    try:
        return {
            (AgentType(row.agent_type), row.cl_name, row.raw_suffix) for row in rows
        }
    except ValueError:
        return None


def sync_wiped_dismissals(
    plan: WipePlan,
    dismissed_removed: set[DismissedIdentity] | None,
    bundle_identities: set[DismissedIdentity] | None,
) -> None:
    """Show the agents again that a wipe took out of the dismissed sources.

    *dismissed_removed* left the dismissed-agents file. *bundle_identities* are
    what the bundle index held before the removal. ``None`` means unknown.
    """
    try:
        gone = _proven_gone(plan, dismissed_removed, bundle_identities)
        if gone is None:
            _lifecycle.sync_dismissed_agent_artifact_index(force=True)
        elif gone:
            _lifecycle.update_dismissed_agent_artifact_index(removed=gone)
    except Exception:  # noqa: BLE001 - the index is derived and repairs itself
        log.debug("could not update the artifact index after a wipe", exc_info=True)


def _proven_gone(
    plan: WipePlan,
    dismissed_removed: set[DismissedIdentity] | None,
    bundle_identities: set[DismissedIdentity] | None,
) -> set[DismissedIdentity] | None:
    from sase.ace.dismissed_agents import read_dismissed_agents

    if dismissed_removed is None or bundle_identities is None:
        return None
    if any(path.exists() for path in plan.bundle_paths):
        return None
    remaining = hidden_bundle_identities(plan.suffixes)
    if remaining is None:
        return None
    gone = (dismissed_removed | bundle_identities) - remaining
    if not gone:
        return gone
    try:
        # Somebody may have dismissed the same agent again in the meantime.
        return gone - read_dismissed_agents()
    except (OSError, ValueError):
        return None


__all__ = ["DismissedIdentity", "hidden_bundle_identities", "sync_wiped_dismissals"]
