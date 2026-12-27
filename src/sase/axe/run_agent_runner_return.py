"""The first step of a runner that brings its agent back after a restart."""

from __future__ import annotations

import os
import sys

from sase.agent.runner_start import runner_start_dir
from sase.axe.run_agent_runner_cli import parse_runner_args
from sase.env_contracts import SASE_AGENT_RETURN_ID_ENV
from sase.reboot.launch import Launch, LaunchError

#: How long the launcher may take to move the claim and grant the launch.
_LAUNCHER_SECONDS = 120.0


def take_up_return(argv: list[str]) -> bool:
    """Return whether this runner brings its agent back.

    Such a runner may only go on if its launch was granted to it. If not, this
    exits before anything was written about the turn, because another process may
    own it. An ordinary runner goes on at once.
    """
    launch_id = os.environ.pop(SASE_AGENT_RETURN_ID_ENV, None)
    if launch_id is None:
        return False
    args = parse_runner_args(argv)
    turn_dir = runner_start_dir(
        args.project_file, args.timestamp, is_home_mode=args.is_home_mode
    )
    try:
        Launch(launch_id).take_up(turn_dir, seconds=_LAUNCHER_SECONDS)
    except LaunchError as error:
        sys.exit(f"This process does not bring the agent back: {error}")
    print("\n=== Back after a restart of the machine ===\n", flush=True)
    return True


__all__ = ["take_up_return"]
