"""Settle, before an agent starts, whether it may have another agent's bead.

:func:`refuse_or_stamp_takeover` runs before a launch takes a workspace. It
refuses the launch, or it stamps the permission to take the bead over into the
runner's environment. The runner checks again when it claims the bead (see
:mod:`sase.axe.run_agent_runner_bead`), and without a stamp it never takes a
bead that somebody else is working on. That is what keeps an automatic restart
of the earlier agent away from a bead it has lost.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Mapping, MutableMapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from sase.agent.start_refusal import StartRefusedError

if TYPE_CHECKING:
    from sase.bead.model import Issue
    from sase.bead.takeover import BeadClaimer, BeadTakeoverCheck

SASE_AGENT_BEAD_TAKEOVER_ENV = "SASE_AGENT_BEAD_TAKEOVER"

#: How long a launch waits for the TUI to write its proc into the relaunch hold
#: that the TUI took for it. That happens right after the proc was started.
_OWN_HOLD_SECONDS = 3.0

_logger = logging.getLogger(__name__)


class BeadTakeoverRefusedError(StartRefusedError):
    """An agent may not have the bead, because it belongs to another agent."""

    loop_outcome = "failed"


@dataclass(frozen=True, slots=True)
class BeadTakeoverPermission:
    """The permission to take one bead over, if the rule still allows it."""

    bead_id: str
    assignee: str | None
    """The only agent it may be taken from; ``None`` lets the rule alone decide."""

    launch_proc_id: str | None = None

    def env(self) -> dict[str, str]:
        """Return the one-shot variable that hands this to the runner."""
        payload = {
            "bead_id": self.bead_id,
            "assignee": self.assignee,
            "launch_proc_id": self.launch_proc_id,
        }
        return {
            SASE_AGENT_BEAD_TAKEOVER_ENV: json.dumps(
                payload, sort_keys=True, separators=(",", ":")
            )
        }


def consume_bead_takeover_permission(
    env: MutableMapping[str, str], bead_id: str
) -> BeadTakeoverPermission | None:
    """Take the stamp out of *env*; return it if it is for *bead_id*."""
    raw = env.pop(SASE_AGENT_BEAD_TAKEOVER_ENV, None)
    try:
        payload = json.loads(raw or "null")
    except ValueError:
        return None
    if not isinstance(payload, dict) or payload.get("bead_id") != bead_id:
        return None
    assignee = payload.get("assignee")
    proc_id = payload.get("launch_proc_id")
    if not isinstance(assignee, str) or not assignee:
        return None
    return BeadTakeoverPermission(
        bead_id, assignee, proc_id if isinstance(proc_id, str) and proc_id else None
    )


def refuse_or_stamp_takeover(
    project: str, prompt: str, env: Mapping[str, str]
) -> dict[str, str]:
    """Return *env* for the launch of *prompt*, stamped if it takes a bead over.

    Raises :class:`BeadTakeoverRefusedError` when the bead belongs to an agent
    that may still work on it, or whose work is not safe yet.

    It decides nothing for a closed or free bead, for the bead's own agent, or
    for the callers that settle ownership themselves: ``sase bead work`` and the
    recovery of a stranded bead. It also lets a launch pass when the store cannot
    be read, because the runner's claim refuses whatever has no stamp.
    """
    launch = {
        key: value for key, value in env.items() if key != SASE_AGENT_BEAD_TAKEOVER_ENV
    }
    bead_id = _launch_bead_id(prompt)
    if bead_id is None or _settles_ownership_itself(launch, bead_id):
        return launch
    found = _read_bead(project, bead_id)
    if found is None:
        return launch
    issue, beads_dir = found
    permission = _settle(project, issue, beads_dir, _claimer(prompt, launch))
    if permission is None:
        return launch
    if _starts_automatically(launch):
        raise BeadTakeoverRefusedError(
            f"Nothing was started for bead {issue.id}: it belongs to "
            f"{permission.assignee}, and an automatic restart never takes a bead over."
        )
    return {**launch, **permission.env()}


def refuse_held_bead(project: str, bead_id: str, agent_name: str | None = None) -> None:
    """Raise unless a new agent may have *bead_id*, whatever session it will join.

    A member of the session that has the bead counts as its owner, so a launch
    that joins a dead agent's session on its own account has to ask here first.
    *agent_name* is the name the new agent was given, if any.
    """
    from sase.bead.takeover import BeadClaimer, session_of

    found = _read_bead(project, bead_id)
    if found is not None:
        _settle(project, *found, BeadClaimer(agent_name, session_of(agent_name)))


def _settle(
    project: str, issue: Issue, beads_dir: Path, claimer: BeadClaimer
) -> BeadTakeoverPermission | None:
    """Return the permission *claimer* needs, or ``None`` if it needs none.

    Raises when the bead stays with the agent that has it.
    """
    from sase.bead.takeover import bead_holder, held_by_another_agent
    from sase.bead.takeover_unpublished import with_unpublished_takeover
    from sase.ops.models import PROC_ID_ENV

    if not held_by_another_agent(with_unpublished_takeover(project, issue), claimer):
        return None
    proc_id = os.environ.get(PROC_ID_ENV, "").strip() or None
    check = _check(project, issue, claimer, beads_dir, proc_id)
    if check.refused:
        raise refusal(check, project)
    if not check.allowed:
        return None
    return BeadTakeoverPermission(issue.id, bead_holder(check.issue), proc_id)


def refusal(check: BeadTakeoverCheck, project: str) -> BeadTakeoverRefusedError:
    """Return the error that explains a refused *check*."""
    from sase.bead.takeover_messages import refusal_message

    return BeadTakeoverRefusedError(refusal_message(check, project))


def _check(
    project: str,
    issue: Issue,
    claimer: BeadClaimer,
    beads_dir: Path,
    proc_id: str | None,
) -> BeadTakeoverCheck:
    from sase.bead.takeover import check_bead_takeover

    until = time.monotonic() + _OWN_HOLD_SECONDS
    while True:
        check = check_bead_takeover(
            project,
            issue,
            claimer,
            beads_dir=beads_dir,
            own_launch_proc_id=proc_id,
        )
        if (
            proc_id is None
            or check.decision.holder_kind != "relaunch"
            or time.monotonic() >= until
        ):
            return check
        time.sleep(0.25)


def _launch_bead_id(prompt: str) -> str | None:
    """Return the bead that ``%id(…, bead=…)`` names in *prompt*."""
    if "bead" not in prompt or "%" not in prompt:
        return None
    from sase.macro.directive_edit import prompt_id_arguments

    try:
        arguments = prompt_id_arguments(prompt)
    except ValueError:  # The launch itself reports a bad directive.
        return None
    return None if arguments is None else arguments[1].get("bead", "").strip() or None


def _read_bead(project: str, bead_id: str) -> tuple[Issue, Path] | None:
    from sase.bead.store_locator import canonical_beads_dir_for_project
    from sase.core import bead_read_facade as store

    if not project or project == "home":
        return None
    try:
        beads_dir = canonical_beads_dir_for_project(project)
        if beads_dir is None:
            return None
        return store.show(beads_dir, bead_id), beads_dir
    except KeyError:
        # A bead that was just created. The claim refreshes its store for it.
        return None
    except Exception:  # noqa: BLE001 - see refuse_or_stamp_takeover.
        _logger.warning(
            "Could not read bead %s before the launch", bead_id, exc_info=True
        )
        return None


def _claimer(prompt: str, env: Mapping[str, str]) -> BeadClaimer:
    from sase.agent.agent_session_attach import load_agent_session_attach_plan_from_env
    from sase.agent.multi_prompt_references import extract_static_name_directive
    from sase.bead.takeover import BeadClaimer, session_of

    attach = load_agent_session_attach_plan_from_env(dict(env))
    if attach is not None:
        return BeadClaimer(attach.agent_name, attach.parent_base)
    name = env.get("SASE_AGENT_PLANNED_NAME") or extract_static_name_directive(prompt)
    return BeadClaimer(name, session_of(name))


def _settles_ownership_itself(env: Mapping[str, str], bead_id: str) -> bool:
    from sase.agent.escalation_lineage import ESCALATION_LINEAGE_ENV
    from sase.agent.force_reuse_bead import SASE_AGENT_FORCE_REUSE_BEAD_ENV
    from sase.bead.work_types import SASE_BEAD_ID_ENV

    if env.get(ESCALATION_LINEAGE_ENV):
        return True
    # A forced name reuse passes the bead too, but it only covers that name.
    return (
        env.get(SASE_BEAD_ID_ENV) == bead_id
        and SASE_AGENT_FORCE_REUSE_BEAD_ENV not in env
    )


def _starts_automatically(env: Mapping[str, str]) -> bool:
    from sase.agent.auto_restart.provenance import PROVENANCE_ENV

    return bool(env.get(PROVENANCE_ENV) or env.get("SASE_AGENT_RETRY_OF_TIMESTAMP"))


__all__ = [
    "BeadTakeoverRefusedError",
    "BeadTakeoverPermission",
    "SASE_AGENT_BEAD_TAKEOVER_ENV",
    "consume_bead_takeover_permission",
    "refusal",
    "refuse_held_bead",
    "refuse_or_stamp_takeover",
]
