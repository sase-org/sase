"""Tie a runner to the launch unit that dispatched it.

The admission journal of a queued launch says that a unit is being dispatched
before anything is spawned, and says that it was launched only afterwards. If
the process in between dies, only the runner itself can prove that it exists,
so the runner records which unit it came from.
"""

from __future__ import annotations

import os
from collections.abc import MutableMapping

LAUNCH_UNIT_FIELD = "launch_unit"
_SASE_LAUNCH_UNIT_ENV = "SASE_LAUNCH_UNIT"


def launch_unit_key(request_id: str, logical_id: str, fingerprint: str) -> str:
    """Return the name of one dispatch.

    The same prompt launched twice has the same fingerprint, so the request
    has to be part of it.
    """
    return f"{request_id}/{logical_id}/{fingerprint}"


def launch_unit_env(
    request_id: str | None, logical_id: str, fingerprint: str
) -> dict[str, str]:
    """Return the environment that tells a runner which unit it was started for."""
    env = {
        "SASE_LAUNCH_DISPATCH_FINGERPRINT": fingerprint,
        "SASE_LAUNCH_LOGICAL_ID": logical_id,
    }
    if request_id:
        env[_SASE_LAUNCH_UNIT_ENV] = launch_unit_key(
            request_id, logical_id, fingerprint
        )
    return env


def consume_launch_unit_env() -> dict[str, str]:
    """Take this runner's launch unit out of its environment, as metadata."""
    unit = os.environ.pop(_SASE_LAUNCH_UNIT_ENV, None)
    return {LAUNCH_UNIT_FIELD: unit} if unit else {}


def scrub_launch_unit_env(env: MutableMapping[str, str]) -> None:
    """Remove an ancestor's launch unit from *env*."""
    env.pop(_SASE_LAUNCH_UNIT_ENV, None)


__all__ = [
    "LAUNCH_UNIT_FIELD",
    "consume_launch_unit_env",
    "launch_unit_env",
    "launch_unit_key",
    "scrub_launch_unit_env",
]
