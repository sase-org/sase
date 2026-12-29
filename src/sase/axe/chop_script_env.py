"""The environment in which a job script runs."""

from __future__ import annotations

from pathlib import Path

from sase.bead.changes.origin import bead_event_origin_env

from .chop_agents import build_chop_launch_env
from .chop_env import add_job_env_aliases, chop_target_env, resolve_chop_env
from .config import ChopConfig
from .state import ChopRunSource


def script_job_env(
    lumberjack_name: str,
    chop: ChopConfig,
    *,
    run_id: str,
    result_path: Path,
    source: ChopRunSource,
    dry_run: bool,
    verbose: bool,
) -> dict[str, str]:
    """Return what the script gets on top of the scheduler's own environment.

    Raises whatever keeps a configured value from being resolved.
    """
    env = resolve_chop_env(chop.env)
    env.update(chop_target_env(chop.target_key, chop.target))
    env.update(
        build_chop_launch_env(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            prompt=None,
            run_id=run_id,
        )
    )
    if verbose:
        env["SASE_CHOP_VERBOSE"] = "1"
    env["SASE_CHOP_RESULT_FILE"] = str(result_path)
    env["SASE_CHOP_SOURCE"] = source
    env["SASE_CHOP_DRY_RUN"] = "1" if dry_run else "0"
    env.update(bead_event_origin_env("host"))
    add_job_env_aliases(env)
    return env


__all__ = ["script_job_env"]
