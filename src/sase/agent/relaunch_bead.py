"""Keep the launch bead when a person edits and relaunches an agent in the TUI.

Every member of a research swarm records the bead it was launched for, but only
one of them names it in its prompt. The TUI relaunches an agent from its prompt
alone, so without this the others would lose the bead, and canceling it would
leave them running.

Only ``sase run`` asks here, for launches that the TUI submits. ``sase agent
restart``, automatic retries, the hijack start-over and ``sase bead work`` pass
the launch bead on themselves.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sase.agent.launch_guard import LaunchUnitInput

_logger = logging.getLogger(__name__)

_SegmentEnvs = list[dict[str, str] | None]


def with_relaunched_launch_beads(
    prompt: str,
    segment_envs: _SegmentEnvs | None = None,
    *,
    launch_units: Sequence[LaunchUnitInput] | None = None,
) -> _SegmentEnvs | None:
    """Return *segment_envs* plus the launch bead of each agent *prompt* replaces.

    The launcher wants one environment for each segment of *prompt*, or for each
    of *launch_units* when there are any. Without a launch bead to add, this
    returns *segment_envs* as it is.

    Call this before the replaced names are wiped, because that deletes the
    metadata this reads. A lookup that fails is logged and never fails the
    launch: that agent then starts without a launch bead.
    """
    beads = [
        _replaced_launch_bead_env(segment)
        for segment in _launched_segments(prompt, launch_units)
    ]
    if not any(beads):
        return segment_envs
    envs = segment_envs or [None] * len(beads)
    return [
        {**(env or {}), **bead} if bead else env
        for env, bead in zip(envs, beads, strict=True)
    ]


def _launched_segments(
    prompt: str, launch_units: Sequence[LaunchUnitInput] | None
) -> list[str]:
    if launch_units is not None:
        return [unit.prompt for unit in launch_units]
    from sase.agent.multi_prompt import parse_multi_prompt

    try:
        return parse_multi_prompt(prompt).segments
    except ValueError:
        # The launcher parses the prompt again and reports what is wrong with it.
        return []


def _replaced_launch_bead_env(segment: str) -> dict[str, str]:
    """Return the launch bead of the agent *segment* replaces, if it had one."""
    try:
        return _find_replaced_launch_bead(segment)
    except Exception:  # noqa: BLE001 - a launch must not depend on this read.
        _logger.warning(
            "Could not find the launch bead of a relaunched agent; "
            "starting it without one",
            exc_info=True,
        )
        return {}


def _find_replaced_launch_bead(segment: str) -> dict[str, str]:
    from sase.agent.launch_validation import iter_explicit_launch_name_directives

    directive = next(iter(iter_explicit_launch_name_directives(segment)), None)
    # The runner records a bead that the prompt names.
    if directive is None or directive.name_template or directive.bead_id:
        return {}
    replaced = _replaced_agent_name(directive)
    if replaced is None:
        return {}

    from sase.agent.launch_bead import relaunched_launch_bead_env
    from sase.agent.names import find_named_agent
    from sase.axe.agent_meta import read_live_agent_meta
    from sase.finalizers.commit_expectation_facts import project_name_for_artifacts_dir

    agent = find_named_agent(replaced, include_dead=True)
    if agent is None:
        return {}
    meta = read_live_agent_meta(agent.artifacts_dir)
    project = project_name_for_artifacts_dir(agent.artifacts_dir)
    if project is None or not _stays_in_clan(directive, meta.get("agent_clan")):
        return {}
    return relaunched_launch_bead_env(meta, project)


def _replaced_agent_name(directive: Any) -> str | None:
    """Return the agent that a launch under *directive*'s name stands for.

    Kill-and-edit takes over the name itself. Retry-and-edit leaves the agent
    alone and starts another one under a name made from it.
    """
    if directive.force_reuse:
        return str(directive.name)
    from sase.agent.names import retry_source_name

    return retry_source_name(directive.name)


def _stays_in_clan(directive: Any, clan: object) -> bool:
    """Return whether the launch joins *clan*, the one its predecessor was in.

    An agent that a person takes out of its swarm is on its own from then on.
    A session member names no clan, because it always joins its session's.
    """
    if not isinstance(clan, str) or not clan:
        return True
    if directive.agent_session_attach_parent is not None:
        return True
    if directive.clan is None:
        return False
    from sase.core.agent_identity_facade import current_owner_agent_name_key

    return current_owner_agent_name_key(directive.clan) == current_owner_agent_name_key(
        clan
    )


__all__ = ["with_relaunched_launch_beads"]
