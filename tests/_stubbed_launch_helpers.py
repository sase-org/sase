"""Run real launches up to the spawn, for tests that compare what would start."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.agent.launch_types import AgentLaunchResult
from sase.agent.multi_prompt_vcs import SegmentVcsContext
from sase.macro.models import InputArg, InputType, Macro
from tests._macro_swarm_helpers import patch_catalog, xp
from tests._multi_prompt_launcher_launch_helpers import spawn_result_with_planned_name
from tests._project_fanout_helpers import patch_fanout_catalog

CREW = xp(
    "crew",
    "%id:{@c}.plan Plan {{ task }}\n---\n%wait:{@c}.plan Build {{ task }}",
    inputs=[InputArg(name="task", type=InputType.TEXT)],
)
MODELS = xp("models", "%{%m:opus | %m:sonnet} review it")


def isolate_launch_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    """Launch as a person from an empty SASE home with the fan-out projects."""
    from sase.agent.names import reset_name_registry_caches_for_tests

    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SASE_HOME", str(home / ".sase"))
    monkeypatch.setenv("SASE_PROMPT_AUTHORSHIP", "human")
    monkeypatch.delenv("SASE_AGENT", raising=False)
    monkeypatch.chdir(home)
    reset_name_registry_caches_for_tests()
    patch_fanout_catalog(monkeypatch)


@contextmanager
def macro_catalog(*macros: Macro) -> Iterator[None]:
    """Serve *macros* to swarm expansion and to ordinary expansion."""
    catalog = {macro.name: macro for macro in (CREW, MODELS, *macros)}
    with (
        patch_catalog(catalog),
        patch("sase.macro.processor.get_all_macros", return_value=catalog),
    ):
        yield


@contextmanager
def stubbed_launch() -> Iterator[list[str]]:
    """Yield a list that records the prompt of each agent a launch starts."""
    prompts: list[str] = []

    def _spawn(**kwargs: object) -> AgentLaunchResult:
        prompts.append(str(kwargs["prompt"]))
        return spawn_result_with_planned_name(**kwargs)

    execution = "sase.agent.multi_prompt_launch_execution"
    with (
        patch("sase.agent.launcher.spawn_agent_subprocess", side_effect=_spawn),
        patch(f"{execution}.resolve_segment_vcs_context", _home_context),
        patch(
            "sase.agent.multi_prompt_launch_plan.resolve_segment_vcs_context",
            _home_context,
        ),
        patch("sase.agent.launch_cwd_single.launch_single_agent", _launch_one),
        patch("sase.agent.launch_cwd_agents.launch_single_agent", _launch_one),
        patch(
            "sase.agent.launch_projects.extract_known_project_vcs_launch_ref",
            return_value=None,
        ),
        patch("sase.history.prompt.add_or_update_prompt"),
        patch(
            "sase.main.utils.ensure_project_file_and_get_workspace_num",
            return_value=(None, None, None),
        ),
    ):
        yield prompts


def _home_context(*, prompt: str, **_kwargs: object) -> SegmentVcsContext:
    """Launch every agent from home, so no test clones or claims a project."""
    return SegmentVcsContext(
        cl_name="home",
        project_file="/tmp/home.sase",
        project_name="home",
        is_home_mode=True,
        vcs_ref=None,
        history_sort_key="home",
        update_target="",
    )


def _launch_one(query: str, **_kwargs: object) -> list[AgentLaunchResult]:
    from sase.agent import launcher

    return [launcher.spawn_agent_subprocess(prompt=query)]
