"""Canonical publication keys for agent-local hood names."""

from __future__ import annotations

from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    agent_local_hood,
    agent_name_ancestors,
)

PUBLICATION_SHARDED_HOOD_ROOTS = frozenset({"research"})
_LOCAL_IDENTITY = AgentIdentitySnapshot.unconfigured()


def publication_hood(
    name: str,
    identity: AgentIdentitySnapshot | None = None,
) -> str:
    """Return the disjoint publication hood containing *name*."""

    snapshot = identity if identity is not None else _LOCAL_IDENTITY
    root = agent_local_hood(name, snapshot)
    if root not in PUBLICATION_SHARDED_HOOD_ROOTS:
        return root
    ancestors = agent_name_ancestors(name, snapshot)
    if len(ancestors) < 2:
        return root
    shard = ancestors[1]
    return shard if "--" not in shard else root


def in_publication_hood(
    name: str,
    hood: str,
    identity: AgentIdentitySnapshot | None = None,
) -> bool:
    """Return whether *name* publishes to *hood*."""

    return publication_hood(name, identity) == hood


def sharded_hood_root(hood: str) -> str | None:
    """Return the sharded root for an exact or dotted child hood."""

    for root in PUBLICATION_SHARDED_HOOD_ROOTS:
        if hood == root or hood.startswith(f"{root}."):
            return root
    return None


__all__ = [
    "PUBLICATION_SHARDED_HOOD_ROOTS",
    "in_publication_hood",
    "publication_hood",
    "sharded_hood_root",
]
