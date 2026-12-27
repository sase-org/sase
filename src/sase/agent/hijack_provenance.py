"""What the markers of a hijacked turn repeat about who holds it.

This stays outside :mod:`sase.agent.hijack`, because the runner and the TUI
startup path must not load that package.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def provenance_fields(source: Mapping[str, Any]) -> dict[str, Any]:
    """Return the origin that *source* records, to repeat in another marker.

    *source* is a ledger record, a stop intent or a ``recovery`` object. A
    personal hijack adds nothing, because a marker without these fields is
    personal. Anything else is repeated as it is, even if it makes no sense:
    :func:`sase.agent.hijack.core.agent_hijack_provenance` judges it.
    """
    fields: dict[str, Any] = {}
    if source.get("origin") not in (None, "person"):
        fields["origin"] = source["origin"]
    if source.get("restart_id") is not None:
        fields["restart_id"] = source["restart_id"]
    return fields


__all__ = ["provenance_fields"]
