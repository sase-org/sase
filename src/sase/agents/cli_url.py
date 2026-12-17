"""Print the hosted page URL for one agent."""

from __future__ import annotations

import argparse

from sase.sdd.agent_urls import AgentUrlLookup


def handle_agent_url(args: argparse.Namespace) -> int:
    """Leave stdout empty when local metadata cannot identify a hosted page."""
    url = AgentUrlLookup().resolve(args.name, directory=args.cwd)
    if url is None:
        return 1
    print(url)
    return 0
