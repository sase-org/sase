"""Patchable dependency wrappers for mobile agent internals."""

from __future__ import annotations

import sys
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, TypeVar

from sase.agent.launcher import AgentLaunchResult
from sase.agent.launcher import launch_agents_from_cwd as _real_launch_agents_from_cwd
from sase.agent.names import allocate_retry_name as _real_allocate_retry_name
from sase.agent.running import KillResult, RunningAgentInfo
from sase.agent.running import kill_named_agent as _real_kill_named_agent
from sase.agent.running import list_all_agents as _real_list_all_agents
from sase.agent.running import list_running_agents as _real_list_running_agents

T = TypeVar("T", bound=Callable[..., object])

if TYPE_CHECKING:
    from sase.history.prompt_store import PromptOrigin


def _facade_override(name: str, fallback: T) -> T:  # noqa: UP047
    module = sys.modules.get("sase.integrations.mobile_agents")
    if module is None:
        return fallback
    value = module.__dict__.get(name)
    if callable(value) and value is not globals().get(name):
        return value  # type: ignore[return-value]
    return fallback


def launch_agents_from_cwd(
    prompt: str,
    *,
    origin: PromptOrigin | None = None,
    segment_extra_env: Sequence[dict[str, str] | None] | None = None,
) -> list[AgentLaunchResult]:
    """Launch *prompt* through the real launcher (or patched test override).

    The ``origin`` prompt-history marker and what a retry hands on to each
    segment go to the real launcher; test overrides keep the legacy
    single-argument contract.
    """
    func = _facade_override("launch_agents_from_cwd", _real_launch_agents_from_cwd)
    if func is _real_launch_agents_from_cwd:
        if segment_extra_env is not None:
            return func(prompt, origin=origin, segment_extra_env=segment_extra_env)
        return func(prompt, origin=origin)
    return func(prompt)


def allocate_retry_name(name: str) -> str:
    return _facade_override("allocate_retry_name", _real_allocate_retry_name)(name)


def kill_named_agent(
    name: str,
    *,
    exact_name: bool,
    retain_for_retry: bool = False,
) -> KillResult:
    func = _facade_override("kill_named_agent", _real_kill_named_agent)
    return func(
        name,
        exact_name=exact_name,
        retain_for_retry=retain_for_retry,
    )


def list_all_agents(
    *,
    project: str | None = None,
) -> list[RunningAgentInfo]:
    override = _facade_override("list_all_agents", _real_list_all_agents)
    if override is not _real_list_all_agents:
        return override()
    return _real_list_all_agents(project=project)


def list_running_agents(
    *,
    project: str | None = None,
) -> list[RunningAgentInfo]:
    override = _facade_override("list_running_agents", _real_list_running_agents)
    if override is not _real_list_running_agents:
        return override()
    return _real_list_running_agents(project=project)
