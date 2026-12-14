"""LaunchApproval requests for prompts that start several agents."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.agent.launch_request import create_launch_approval_request
from sase.agent.launch_request_response import dispatch_approved_launch_request
from sase.agent.launch_request_types import LaunchRequestError
from sase.agent.launch_types import AgentLaunchResult
from tests._launch_admission_helpers import agent_result
from tests._macro_swarm_helpers import patch_catalog, xp
from tests._project_fanout_helpers import patch_fanout_catalog

TWO_PROJECTS = "%{+bob-cli | +sase} do x"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setenv("SASE_PROMPT_AUTHORSHIP", "human")
    monkeypatch.delenv("SASE_AGENT", raising=False)
    monkeypatch.chdir(tmp_path)
    patch_fanout_catalog(monkeypatch)


def _request(prompt: str, *, max_slots: int) -> tuple[dict[str, Any], str, Path]:
    """Create a request, returning its payload, preview, and bundle."""
    result = create_launch_approval_request(
        {
            "schema_version": 1,
            "prompt": prompt,
            "reason": "count agents",
            "max_slots": max_slots,
        }
    )
    payload = json.loads(result.request_path.read_text(encoding="utf-8"))["payload"]
    preview = result.preview_path.read_text(encoding="utf-8")
    return payload, preview, result.response_dir


def _headings(preview: str) -> list[str]:
    return [line for line in preview.splitlines() if line.startswith("## Agent ")]


@pytest.mark.parametrize(
    ("prompt", "agents"),
    [
        (TWO_PROJECTS, 2),
        ("%{a | b} +sase x\n---\n+sase y", 3),
        ("%id:audit %r:2 %{+bob-cli | +sase} do x", 4),
    ],
)
def test_max_slots_is_checked_against_the_real_count(prompt: str, agents: int) -> None:
    payload, preview, _bundle = _request(prompt, max_slots=agents)

    assert payload["slot_count"] == len(payload["slots"]) == agents
    assert f"**{agents} agents**" in preview
    with pytest.raises(LaunchRequestError, match=rf"plans {agents} slot\(s\)"):
        _request(prompt, max_slots=agents - 1)


def test_each_heading_names_the_agents_own_project() -> None:
    payload, preview, _bundle = _request(
        f"{TWO_PROJECTS}\n---\n#gh:my_pr do y\n---\ndo z", max_slots=4
    )

    assert _headings(preview) == [
        "## Agent 1 of 4 · bob-cli",
        "## Agent 2 of 4 · sase",
        "## Agent 3 of 4 · #gh:my_pr",
        "## Agent 4 of 4 · home",
    ]
    # Keys stay out of the preview text but identify the project in the payload.
    assert payload["slots"][0]["workspace"]["project_name"] == "gh_bobs-org__bob-cli"


def test_an_approved_fan_out_launches_what_the_preview_showed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: a typed unit merged the branches, so both agents ran in one."""
    payload, _preview, bundle = _request(TWO_PROJECTS, max_slots=2)
    launched: list[str] = []

    def _launch(prompt: str, **_kwargs: object) -> list[AgentLaunchResult]:
        launched.append(prompt)
        return [agent_result(tmp_path), agent_result(tmp_path)]

    monkeypatch.setattr("sase.agent.launcher.launch_agents_from_cwd", _launch)
    result = dispatch_approved_launch_request(bundle)

    assert "typed_plan" not in payload
    assert launched == [TWO_PROJECTS]
    assert result.launched_count == 2


def test_one_agent_per_segment_launches_directly() -> None:
    """Regression: typed admission started a swarm's members one at a time."""
    payload, _preview, _bundle = _request("+sase do x\n---\n+bob-cli do y", max_slots=2)

    assert "typed_plan" not in payload
    assert len(payload["launch_units"]) == payload["slot_count"] == 2


def test_typed_prompts_keep_conditions_and_code_visible() -> None:
    payload, preview, _bundle = _request(
        '%if::\n```bash\ntest -f x\n```\n+sase do x\n---\n%proc("make all", cwd=/tmp)',
        max_slots=2,
    )

    assert payload["slot_count"] == 2
    assert "test -f x" in preview
    assert '%proc("make all", cwd=/tmp)' in preview


def test_a_failed_fan_out_is_rolled_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The preview promises all-or-nothing."""
    from sase.agent.multi_prompt_launcher import MultiPromptPartialLaunchError

    _payload, _preview, bundle = _request(TWO_PROJECTS, max_slots=2)
    started = agent_result(tmp_path)
    rolled_back: list[object] = []

    def _launch(_prompt: str, **_kwargs: object) -> list[AgentLaunchResult]:
        raise MultiPromptPartialLaunchError([started], RuntimeError("no workspace"))

    def _roll_back(results: list[AgentLaunchResult]) -> object:
        from types import SimpleNamespace

        rolled_back.extend(results)
        return SimpleNamespace(terminated_pids=(1,), released_workspaces=())

    monkeypatch.setattr("sase.agent.launcher.launch_agents_from_cwd", _launch)
    monkeypatch.setattr(
        "sase.agent.partial_launch.rollback_partial_launch_results", _roll_back
    )

    with pytest.raises(LaunchRequestError, match="Cause: no workspace"):
        dispatch_approved_launch_request(bundle)
    assert rolled_back == [started]


def test_a_command_that_could_add_agents_makes_the_count_a_minimum(
    tmp_path: Path,
) -> None:
    from sase.agent.launch_request_planning import (
        build_preview_plan,
        preview_context,
        preview_slot_contexts,
        preview_slot_labels,
    )
    from sase.agent.launch_preview import (
        build_launch_preview_request,
        render_launch_preview_markdown,
    )

    swarm = xp("swarm", "one $(touch ran)\n---\ntwo")
    with patch_catalog({"swarm": swarm}):
        plan = build_preview_plan("#swarm")
    request = build_launch_preview_request(
        plan=plan.fanout_plan(),
        context=preview_context(),
        source_surface="cli",
        slot_contexts=preview_slot_contexts(plan),
        slot_labels=preview_slot_labels(plan),
        slot_count_exact=plan.exact,
    )

    assert "**at least 2 agents**" in render_launch_preview_markdown(request)
    assert not (tmp_path / "ran").exists()
