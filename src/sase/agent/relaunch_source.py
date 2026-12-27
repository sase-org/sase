"""Retry one agent whose recorded facts are already at hand.

The TUI finds the agent behind an edited prompt by its name. A phone retry knows
its source: it names the agent and has the artifact directory it ran in. So the
clan, the session, the launch bead and the declared tribe come from that
directory, and never from what the name looks like.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any


class RetryPromptError(ValueError):
    """The prompt of a retry cannot be given the retry's name."""


@dataclass(frozen=True)
class _RelaunchSource:
    """The agent that a retry starts again, as its metadata describes it."""

    #: The name it is retried under: its session's when it ran one turn of it.
    name: str
    #: Its ``agent_meta.json``, or empty when that is gone or is another agent's.
    meta: Mapping[str, Any] = field(default_factory=dict)
    project: str | None = None

    @property
    def clan(self) -> str | None:
        clan = self.meta.get("agent_clan")
        return clan if isinstance(clan, str) and clan else None


@dataclass(frozen=True)
class RetryLaunch:
    """A prompt to launch, and the environment for each of its segments."""

    prompt: str
    segment_envs: list[dict[str, str] | None] | None = None


def read_relaunch_source(
    agent_name: str, artifacts_dir: str | None, *, stored_prompt: str | None = None
) -> _RelaunchSource:
    """Read the facts of *agent_name* from the directory it ran in.

    *stored_prompt* only helps when that directory is gone: a clan member's
    dotted name is its own, so ``<clan>.plan`` must not read as a turn of
    ``<clan>``.
    """
    from sase.agent.relaunch_prompt import prompt_facing_agent_name
    from sase.axe.agent_meta import read_live_agent_meta
    from sase.finalizers.commit_expectation_facts import project_name_for_artifacts_dir

    name = prompt_facing_agent_name(agent_name)
    meta = read_live_agent_meta(artifacts_dir) if artifacts_dir else {}
    if artifacts_dir and _describes(meta, name):
        return _RelaunchSource(
            name=_retried_name(name, meta),
            meta=meta,
            project=project_name_for_artifacts_dir(artifacts_dir),
        )
    return _RelaunchSource(
        name=_session_or_own_name(name, _stored_clan_name(stored_prompt))
    )


def prepare_retry_launch(
    prompt: str,
    source: _RelaunchSource,
    *,
    allocate_name: Callable[[str], str],
    edited: bool = False,
) -> RetryLaunch:
    """Name *prompt* as a retry of *source* and hand on what that agent recorded.

    A member joins its clan's generation again, also when its old prompt
    declared the clan. *edited* means that a person wrote *prompt*: one that
    moves the agent to another clan, or takes it out of its own, is followed,
    and then nothing is handed on. Only the segment that stands for the source
    changes.

    Read this before the source is killed.
    """
    from sase.agent.relaunch_bead import retried_agent_segment_envs
    from sase.macro.directives import DirectiveError

    try:
        segments = _segments(prompt)
        index = _source_segment(segments, source)
        segment = segments[index]
        renamed = _named_as_retry(segment, source, allocate_name, edited=edited)
        # For a clan member, the clan that the retry joins decides instead.
        same_agent = source.clan is not None or _may_be_source(segment, source)
    except (DirectiveError, ValueError) as exc:
        raise RetryPromptError(f"Cannot retry '{source.name}': {exc}") from exc
    retry = _with_segment(prompt, segments, index, renamed)
    if not same_agent:
        return RetryLaunch(retry)
    return RetryLaunch(
        retry,
        retried_agent_segment_envs(
            retry, index, meta=source.meta, project=source.project
        ),
    )


def _stored_clan_name(prompt: str | None) -> str | None:
    from sase.macro.directives import DirectiveError

    try:
        return _static_clan_name(prompt) if prompt else None
    except (DirectiveError, ValueError):
        return None


def _describes(meta: Mapping[str, Any], name: str) -> bool:
    """Whether *meta* is that of the agent *name*, or of a turn in its session.

    A name can be reused, so a directory that now describes another agent says
    nothing about this one.
    """
    from sase.plan_chain import agent_session_value

    recorded = {
        _key(value)
        for value in (meta.get("name"), agent_session_value(meta))
        if isinstance(value, str) and value
    }
    return not recorded.isdisjoint({_key(name), _key(_retried_name(name, meta))})


def _retried_name(name: str, meta: Mapping[str, Any]) -> str:
    """Return the session of a turn, and otherwise the agent's own name."""
    from sase.agent.relaunch_prompt import prompt_facing_agent_name
    from sase.plan_chain import AGENT_SESSION_SEPARATOR, agent_session_value

    session = agent_session_value(meta)
    if isinstance(session, str) and session:
        session = prompt_facing_agent_name(session)
        if name == session or name.startswith(f"{session}{AGENT_SESSION_SEPARATOR}"):
            return session
    return _session_or_own_name(name, meta.get("agent_clan"))


def _session_or_own_name(name: str, clan: object) -> str:
    from sase.plan_chain import agent_session_base

    return agent_session_base(name, agent_clan=clan) or name


def _segments(prompt: str) -> list[str]:
    from sase.agent.multi_prompt import parse_multi_prompt

    try:
        segments = parse_multi_prompt(prompt).segments
    except ValueError:
        # The launcher parses the prompt again and reports what is wrong with it.
        return [prompt]
    end = 0
    for segment in segments:
        start = prompt.find(segment, end)
        if start < 0:
            return [prompt]
        end = start + len(segment)
    return segments if len(segments) > 1 else [prompt]


def _with_segment(prompt: str, segments: list[str], index: int, text: str) -> str:
    """Return *prompt* with only its segment at *index* replaced by *text*."""
    start = end = 0
    for segment in segments[: index + 1]:
        start = prompt.index(segment, end)
        end = start + len(segment)
    return prompt[:start] + text + prompt[end:]


def _source_segment(segments: list[str], source: _RelaunchSource) -> int:
    """Return which segment of a prompt for several agents is the retry."""
    names = [_static_name(segment) for segment in segments]
    for index, name in enumerate(names):
        if name is not None and _names_source(name, source):
            return index
    return next((index for index, name in enumerate(names) if name is None), 0)


def _may_be_source(segment: str, source: _RelaunchSource) -> bool:
    name = _static_name(segment)
    return name is None or _names_source(name, source)


def _names_source(name: str, source: _RelaunchSource) -> bool:
    from sase.agent.names import (
        AgentNameTemplateError,
        is_agent_name_template,
        match_agent_name_template,
    )

    if not is_agent_name_template(name):
        return _key(name) == _key(source.name)
    try:
        return match_agent_name_template(name, source.name) is not None
    except AgentNameTemplateError:
        return False


def _named_as_retry(
    segment: str,
    source: _RelaunchSource,
    allocate_name: Callable[[str], str],
    *,
    edited: bool,
) -> str:
    from sase.agent.names import is_agent_name_template
    from sase.agent.relaunch_prompt import (
        prompt_facing_agent_name,
        rewrite_retry_prompt_name,
    )

    base = source.name
    if _joins_another_clan(segment, source):
        # The person moved it, so the retry takes its name from the new clan.
        base = _static_name(segment) or base
        if is_agent_name_template(base):
            return segment
    retry_name = prompt_facing_agent_name(allocate_name(base))
    renamed = rewrite_retry_prompt_name(segment, retry_name, current_agent_name=base)
    clan = source.clan
    if (
        clan is None
        or _static_clan_name(renamed) is not None
        or (edited and _static_name(segment) is not None)
    ):
        return renamed
    # A later turn's prompt does not repeat the clan, and new text that names no
    # agent is still for this one.
    from sase.macro.directive_edit import join_prompt_clan

    return join_prompt_clan(renamed, prompt_facing_agent_name(clan))


def _joins_another_clan(segment: str, source: _RelaunchSource) -> bool:
    from sase.agent.names import is_agent_name_template

    clan = _static_clan_name(segment)
    if clan is None or _may_be_source(segment, source):
        return False
    if is_agent_name_template(clan):
        return True
    if source.clan is not None:
        return _key(clan) != _key(source.clan)
    return not source.name.startswith(f"{clan}.")


def _static_clan_name(prompt: str) -> str | None:
    from sase.agent.multi_prompt_references import extract_static_clan_directive

    clan = extract_static_clan_directive(prompt)
    return None if clan is None else clan.name


def _static_name(prompt: str) -> str | None:
    from sase.agent.multi_prompt_references import extract_static_name_directive

    return extract_static_name_directive(prompt)


def _key(name: str) -> str:
    from sase.core.agent_identity_facade import current_owner_agent_name_key

    return current_owner_agent_name_key(name)


__all__ = [
    "RetryLaunch",
    "RetryPromptError",
    "prepare_retry_launch",
    "read_relaunch_source",
]
