"""Keep what an agent was launched as when a person edits and relaunches it.

Every member of a research swarm records the bead it was launched for, but only
one of them names it in its prompt. The TUI relaunches an agent from its prompt
alone, so without this the others would lose the bead, and canceling it would
leave them running. The tribe that the swarm was launched in goes along for the
same reason: a relaunched member only joins its clan, so no prompt names it.

Its queue weight role goes along too. A prompt does not say that its agent is an
epic phase, a lander, or a coder, so without the role a relaunched one would run
at the weight of a planner. The role describes the work and not the swarm, so an
agent keeps it when it leaves its clan. The queue role lines and the urgency level of
its session go with the role, because a later turn's own prompt does not repeat them.

``sase run`` asks here for launches that the TUI submits, and a phone retry asks
for the agent it names. ``sase agent restart``, automatic retries, the hijack
start-over and ``sase bead work`` pass all of it on themselves.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sase.agent.launch_guard import LaunchUnitInput

_logger = logging.getLogger(__name__)

_LOOKUP_FAILED = (
    "Could not find the launch bead of a relaunched agent, the tribe of its clan, "
    "or its weight role; starting it without them"
)

_SegmentEnvs = list[dict[str, str] | None]


def with_relaunched_launch_beads(
    prompt: str,
    segment_envs: _SegmentEnvs | None = None,
    *,
    launch_units: Sequence[LaunchUnitInput] | None = None,
) -> _SegmentEnvs | None:
    """Return *segment_envs* plus what each agent *prompt* replaces hands on.

    That is its launch bead, the tribe its clan was launched in, and its queue
    weight role.

    The launcher wants one environment for each segment of *prompt*, or for each
    of *launch_units* when there are any. Without anything to add, this
    returns *segment_envs* as it is.

    Call this before the replaced names are wiped, because that deletes the
    metadata this reads. A lookup that fails is logged and never fails the
    launch: that agent then starts without them.
    """
    handed_on = [
        _replaced_agent_env(segment)
        for segment in _launched_segments(prompt, launch_units)
    ]
    if not any(handed_on):
        return segment_envs
    envs = segment_envs or [None] * len(handed_on)
    return [
        {**(env or {}), **replaced} if replaced else env
        for env, replaced in zip(envs, handed_on, strict=True)
    ]


def retried_agent_segment_envs(
    prompt: str, index: int, *, meta: Mapping[str, Any], project: str | None
) -> _SegmentEnvs | None:
    """Return the environments for *prompt*, whose segment *index* retries *meta*'s agent.

    Like :func:`with_relaunched_launch_beads` for a caller that already knows the
    agent: *meta* is its metadata and *project* owns it. The other segments get
    nothing. ``None`` means that there is nothing to hand on.
    """
    segments = _launched_segments(prompt, None)
    if index >= len(segments):
        return None
    try:
        directive = _named_agent(segments[index])
        env = {} if directive is None else _handed_on_env(directive, meta, project)
    except Exception:  # noqa: BLE001 - a launch must not depend on this read.
        _logger.warning(_LOOKUP_FAILED, exc_info=True)
        return None
    if not env:
        return None
    return [env if position == index else None for position in range(len(segments))]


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


def _replaced_agent_env(segment: str) -> dict[str, str]:
    """Return what the agent *segment* replaces hands on, if there is one."""
    try:
        return _find_replaced_agent_env(segment)
    except Exception:  # noqa: BLE001 - a launch must not depend on this read.
        _logger.warning(_LOOKUP_FAILED, exc_info=True)
        return {}


def _find_replaced_agent_env(segment: str) -> dict[str, str]:
    directive = _named_agent(segment)
    if directive is None:
        return {}
    replaced = _replaced_agent_name(directive)
    if replaced is None:
        return {}

    from sase.agent.names import find_named_agent
    from sase.axe.agent_meta import read_live_agent_meta
    from sase.axe.queue_weight_stamp import relaunch_queue_weight_role_env
    from sase.finalizers.commit_expectation_facts import project_name_for_artifacts_dir
    from sase.legacy_xprompt_names import read_raw_prompt_text

    agent = find_named_agent(replaced, include_dead=True)
    if agent is None:
        return {}
    meta = read_live_agent_meta(agent.artifacts_dir)
    role_meta: Mapping[str, Any] = meta
    role_dir = agent.artifacts_dir
    if directive.force_reuse and directive.agent_session_attach_parent is None:
        # A session's name stands for its latest turn, but kill-and-edit replays
        # the prompt of its first: a planner again, not the coder after it.
        role_dir, role_meta = _first_turn(agent.artifacts_dir, meta)
    replayed_prompt = read_raw_prompt_text(Path(role_dir))
    if directive.bead_id and directive.clan is None:
        return relaunch_queue_weight_role_env(
            role_meta, replayed_prompt=replayed_prompt
        )
    return _handed_on_env(
        directive,
        meta,
        project_name_for_artifacts_dir(agent.artifacts_dir),
        role_meta=role_meta,
        replayed_prompt=replayed_prompt,
    )


def _first_turn(
    artifacts_dir: str, meta: Mapping[str, Any]
) -> tuple[str, Mapping[str, Any]]:
    """Return the directory and metadata of the turn that started *meta*'s session.

    This is the earliest turn whose record is still there.
    """
    from sase.axe.agent_meta import read_live_agent_meta
    from sase.core.agent_artifact_paths import (
        parse_agent_artifact_path,
        resolve_agent_artifact_timestamp_path,
    )

    path = parse_agent_artifact_path(artifacts_dir)
    if path is None:
        return artifacts_dir, meta
    seen = {path.timestamp}
    while (parent := meta.get("parent_timestamp")) and parent not in seen:
        seen.add(parent)
        earlier_dir = str(
            resolve_agent_artifact_timestamp_path(
                path.project_name, path.workflow_dir_name, parent
            )
        )
        earlier = read_live_agent_meta(earlier_dir)
        if not earlier:
            break
        artifacts_dir, meta = earlier_dir, earlier
    return artifacts_dir, meta


def _named_agent(segment: str) -> Any | None:
    """Return the ``%id`` of *segment* when it names one concrete agent."""
    from sase.agent.launch_validation import iter_explicit_launch_name_directives

    directive = next(iter(iter_explicit_launch_name_directives(segment)), None)
    return None if directive is None or directive.name_template else directive


def _handed_on_env(
    directive: Any,
    meta: Mapping[str, Any],
    project: str | None,
    *,
    role_meta: Mapping[str, Any] | None = None,
    replayed_prompt: str | None = None,
) -> dict[str, str]:
    """Return what *meta*'s agent hands on to the launch that *directive* names.

    *role_meta* is the turn whose prompt is replayed, when that is another one,
    and *replayed_prompt* that prompt as it was before a person could edit it.
    """
    from sase.agent.clan_membership import continued_clan_tribe_env
    from sase.agent.launch_bead import relaunched_launch_bead_env
    from sase.axe.queue_weight_stamp import relaunch_queue_weight_role_env

    role_env = relaunch_queue_weight_role_env(
        meta if role_meta is None else role_meta, replayed_prompt=replayed_prompt
    )
    if project is None or not _stays_in_clan(directive, meta.get("agent_clan")):
        return role_env
    return {
        **role_env,
        # The runner records a bead that the prompt names.
        **({} if directive.bead_id else relaunched_launch_bead_env(meta, project)),
        **continued_clan_tribe_env(meta),
    }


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


__all__ = ["retried_agent_segment_envs", "with_relaunched_launch_beads"]
