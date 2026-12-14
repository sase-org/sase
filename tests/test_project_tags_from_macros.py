"""An inline macro cannot pick the project, but its text may mention one."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from sase.agent.launch_request_planning import build_preview_plan
from sase.agent.launch_request_types import LaunchRequestError
from sase.agent.launch_slots import plan_launch_slots
from sase.macro.models import Macro
from sase.project_tags import (
    ProjectTagError,
    reject_project_tag_clusters_after_macro_expansion,
)
from tests._macro_swarm_helpers import xp
from tests._stubbed_launch_helpers import (
    isolate_launch_home,
    macro_catalog,
    stubbed_launch,
)

_DIFF = "Apply this:\n\n-import sys\n+import os\n+home\n+sase = 1"
_PROSE = "Do it like +bob-cli does, or like +home"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_launch_home(monkeypatch, tmp_path)


@pytest.fixture
def launched() -> Iterator[list[str]]:
    with stubbed_launch() as prompts:
        yield prompts


def _m(body: str) -> Macro:
    return xp("m", body)


_ERRORS = [
    # (submitted prompt, body of #m, tags the message names)
    ("#m", "+bob-cli +home do x", "`+bob-cli +home`"),
    ("+sase #m", "+bob-cli +home do x", "`+bob-cli +home`"),
    ("+sase #m", "+home do x", "`+home`"),
    ("+sase #m", "%{+bob-cli | +home} do x", "`+bob-cli +home`"),
    ("#m", "+home do x", "`+home`"),
    # The same, with the target spelled or placed in another way.
    ("+sase #m", "%{old=+bob-cli|new=+home} do x", "`+bob-cli +home`"),
    ("+sase #m", "%{+bob-cli +home | a} do x", "`+bob-cli +home`"),
    ("#m", "%auto +home do x", "`+home`"),
    ("%auto +sase #m", "%m:opus +bob-cli +home do x", "`+bob-cli +home`"),
    ("+bob-cli +sase #m", "+home do x", "`+home`"),
    ("%r:2 +sase #m", "+home do x", "`+home`"),
    # Nothing starts, not even the segments before it.
    ("do y\n---\n+sase #m", "+home do x", "`+home`"),
]


@pytest.mark.parametrize(("prompt", "body", "tags"), _ERRORS)
def test_a_macro_cannot_pick_the_project(
    prompt: str, body: str, tags: str, launched: list[str]
) -> None:
    from sase.agent.launcher import launch_agents_from_cwd

    with macro_catalog(_m(body)):
        with pytest.raises(ProjectTagError, match="inline macro expands") as planned:
            plan_launch_slots(prompt)
        with pytest.raises(LaunchRequestError, match="inline macro expands"):
            build_preview_plan(prompt)
        with pytest.raises(ProjectTagError, match="inline macro expands"):
            launch_agents_from_cwd(prompt, origin="generated")

    assert launched == []
    message = str(planned.value)
    assert f"Put {tags} at the start of the submitted prompt" in message
    # The user never typed the default ref.
    assert "#git:home" not in message


@pytest.mark.parametrize(
    ("prompt", "count"),
    [
        ("+sase #m", 1),
        ("#m", 1),
        ("+bob-cli +sase #m", 2),
        ("+sase %{a | b} #m", 2),
        ("+sase do this: #m", 1),
        ("do y\n---\n+sase #m", 2),
    ],
)
@pytest.mark.parametrize(
    "body",
    [
        _DIFF,
        _PROSE,
        "Compare `+bob-cli` with `+home`",
        "```diff\n+home\n+sase\n```",
    ],
    ids=["diff", "prose", "code-spans", "fence"],
)
def test_text_that_mentions_a_project_launches(
    prompt: str, count: int, body: str, launched: list[str]
) -> None:
    from sase.agent.launcher import launch_agents_from_cwd

    with macro_catalog(_m(body)):
        plan = plan_launch_slots(prompt)
        launch_agents_from_cwd(prompt, origin="generated")

    assert plan.agent_count == len(launched) == count


def test_a_branch_that_mentions_a_project_launches() -> None:
    with macro_catalog(_m("%{Copy what +bob-cli does | Start over}")):
        plan = plan_launch_slots("+sase #m")

    assert [slot.workspace_label for slot in plan.slots] == ["+sase", "+sase"]
    assert "Copy what +bob-cli does" in plan.slots[0].prompt


@pytest.mark.parametrize("body", [_DIFF, _PROSE], ids=["diff", "prose"])
def test_the_runner_passes_macro_text_to_the_agent_unchanged(
    body: str, tmp_path: Path
) -> None:
    from sase.axe.run_agent_runner_setup_prompt import preprocess_prompt_macros

    with macro_catalog(_m(body)):
        prompt, _vcs_tag, _raw = preprocess_prompt_macros("+sase #m", str(tmp_path))

    assert prompt == f"#gh:sase {body}"


def test_the_runner_still_refuses_a_macro_that_picks_a_project(tmp_path: Path) -> None:
    """The macro may have changed since the launch was planned."""
    from sase.axe.run_agent_runner_setup_prompt import preprocess_prompt_macros

    with (
        macro_catalog(_m("+bob-cli do x")),
        pytest.raises(ProjectTagError, match="inline macro expands"),
    ):
        preprocess_prompt_macros("+sase #m", str(tmp_path))


def test_without_a_catalog_only_side_by_side_tags_are_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("catalog unavailable")

    monkeypatch.setattr("sase.project_tags.catalog.load_project_tag_catalog", _fail)

    reject_project_tag_clusters_after_macro_expansion("#gh:sase +home do x")
    with pytest.raises(ProjectTagError, match=r"`\+nosuch`, `\+home`"):
        reject_project_tag_clusters_after_macro_expansion("+nosuch +home do x")
