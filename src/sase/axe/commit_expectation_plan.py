"""Plan-level ``expect_commit`` opt-out for the expected-commit launch stamp.

An approved tale or direct-implementation epic phase (``xsmall``, ``small``,
or ``medium``) may set ``expect_commit: false`` when its work only runs
commands or verifies state. ``large`` and ``xlarge`` phase launches run
``#plan`` as unstamped planners; the proposed tale or child epic carries its
own commit expectation. That plan field is the only thing that turns a
launch stamp's ``mode`` into ``optional``:

- ``sase bead work`` reads it from the phase bead (persisted from the approved
  epic plan when the epic was created) and stamps the phase worker with
  ``source: plan:<ref>#<phase>``;
- every approved-tale coder launch path (in-process accepted plan, plan gate
  turn, and direct approval) reads it from the approved plan file and stamps
  the coder with ``source: plan:<ref>``.

A worker can never opt itself out: the host decides from the approved plan
before the agent starts, and nothing the agent does later changes the mode.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

from sase.axe.commit_expectation_stamp import (
    MODE_OPTIONAL,
    SOURCE_ROLE_CODE,
    SOURCE_WORK_PHASE_BEAD,
    commit_expectation_launch_env,
    recorded_commit_expectation_env,
)

_logger = logging.getLogger(__name__)

_PLAN_SOURCE_PREFIX = "plan:"
# A phase bead's description starts with its epic-plan phase slug and ``: ``;
# a description-less phase gets the generated pointer instead.
_PHASE_SLUG_PREFIX_RE = re.compile(r"^([a-z0-9][a-z0-9_-]*): ")
_GENERATED_PHASE_RE = re.compile(r"^Phase `([^`\s]+)` in approved epic plan ")


def _plan_source(plan_ref: str, fragment: str | None = None) -> str | None:
    """Return ``plan:<ref>[#<fragment>]`` for a stamp source, or ``None``."""
    ref = plan_ref.strip()
    if not ref:
        return None
    if not ref.startswith(_PLAN_SOURCE_PREFIX):
        ref = f"{_PLAN_SOURCE_PREFIX}{ref}"
    fragment = (fragment or "").strip()
    return f"{ref}#{fragment}" if fragment else ref


def phase_plan_id(description: str) -> str | None:
    """Return the epic-plan phase ID a phase bead's description names."""
    for pattern in (_PHASE_SLUG_PREFIX_RE, _GENERATED_PHASE_RE):
        match = pattern.match(description or "")
        if match:
            return match.group(1)
    return None


def phase_commit_expectation_env(
    *,
    expect_commit: bool,
    plan_ref: str,
    phase_id: str,
) -> dict[str, str]:
    """Return the launch request env for one ``work_phase_bead`` worker.

    *phase_id* labels the source of an opted-out phase; it is the epic-plan
    phase ID when known, otherwise the phase bead ID.
    """
    if expect_commit:
        return commit_expectation_launch_env(SOURCE_WORK_PHASE_BEAD)
    source = _plan_source(plan_ref, phase_id) or SOURCE_WORK_PHASE_BEAD
    return commit_expectation_launch_env(source, mode=MODE_OPTIONAL)


def tale_commit_expectation_request(
    plan_file: str | Path,
    *,
    plan_ref: str | None = None,
) -> dict[str, str] | None:
    """Return the recorded launch request for an opted-out approved tale.

    ``None`` when the tale expects a commit or the plan cannot be
    validated as a tale; the coder then keeps the ``role:code`` stamp.
    """
    from sase.plan_approval_actions import require_plan_approval_validation

    try:
        validation = require_plan_approval_validation(
            Path(plan_file).expanduser(), "tale"
        )
    except Exception:
        _logger.warning(
            "could not read expect_commit from approved tale %s",
            plan_file,
            exc_info=True,
        )
        return None
    plan = validation.plan
    if plan is None or plan.expect_commit:
        return None
    source = _plan_source(plan_ref or "") or _plan_source(str(plan_file))
    if source is None:
        return None
    return {"mode": MODE_OPTIONAL, "source": source}


def tale_coder_commit_expectation_env(
    plan_file: str | Path,
    *,
    plan_ref: str | None = None,
) -> dict[str, str]:
    """Return the launch request env for an approved tale's coder."""
    request = tale_commit_expectation_request(plan_file, plan_ref=plan_ref)
    if request is None:
        return commit_expectation_launch_env(SOURCE_ROLE_CODE)
    return recorded_commit_expectation_env(request)


__all__ = [
    "phase_commit_expectation_env",
    "phase_plan_id",
    "tale_coder_commit_expectation_env",
    "tale_commit_expectation_request",
]
