"""An agent's launch request must not take its workspace from prose."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agent.launch_request_targets import reject_workspace_refs_after_prose
from sase.agent.launch_request_types import LaunchRequestError
from tests._macro_swarm_helpers import patch_catalog, xp
from tests._project_fanout_helpers import patch_fanout_catalog


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.chdir(tmp_path)
    patch_fanout_catalog(monkeypatch)


@pytest.mark.parametrize(
    ("prompt", "named"),
    [
        ("Review how +bob-cli does it", "+bob-cli"),
        ("Review how #gh:my_pr does it", "#gh:my_pr"),
        ("Review how #gh_sase does it", "+sase"),
        ("+sase do x\n---\nReview how +bob-cli does it", "+bob-cli"),
        ("%i(x, session=y)\nReview how +bob-cli does it", "+bob-cli"),
        ("Compare %{+sase | +bob-cli} with main", "+sase"),
        ("%{do x | see how +bob-cli does it}", "+bob-cli"),
        ("%{old=do x | new=see how +bob-cli does it}", "+bob-cli"),
        ("%{a | b} see +sase", "+sase"),
        ("#review: see how +bob-cli does it", "+bob-cli"),
        ("#review([[see how +bob-cli does it]]) go", "+bob-cli"),
        ("Quote `+sase`, then use +bob-cli here", "+bob-cli"),
    ],
)
def test_a_ref_after_prose_is_refused(prompt: str, named: str) -> None:
    with pytest.raises(LaunchRequestError) as exc_info:
        reject_workspace_refs_after_prose(prompt)

    message = str(exc_info.value)
    assert f"`{named}` comes after other text" in message
    assert "move it to the start" in message
    assert "backticks" in message


@pytest.mark.parametrize(
    "prompt",
    [
        "Do work",
        "+sase do x",
        "\n  +sase\ndo x",
        "%i(reviewer)\n+sase\ndo x",
        "+sase\n%i(reviewer)\ndo x",
        "#fork:b +sase do x",
        "#fork:b %m:opus #gh:my_pr do x",
        "%{a | b} +sase x",
        "%{%m:opus | %m:sonnet} +sase x",
        "%m:%{opus | sonnet} +sase x",
        "%{+bob-cli | +sase} do x",
        "%{old=+bob-cli | new=+sase} do x",
        "%{+bob-cli do x | +sase do y}",
        "%{+bob-cli | #git:home} do x like #gh:my_pr does",
        "+bob-cli +sase do x",
        "+sase do x\n---\n+bob-cli do y",
        "#gh:sase do it like #gh:my_pr does",
        "%if::\n```bash\ntest -f x\n```\n+sase do x",
        "Review how `+bob-cli` and `#gh:my_pr` do it",
        "Review this:\n```\n+bob-cli\n#gh:my_pr\n```",
        "See\n%macros_enabled:false\n+bob-cli x\n%macros_enabled:true\n",
        "Run chmod +x build.sh and fix #412",
    ],
)
def test_other_prompts_are_kept(prompt: str) -> None:
    reject_workspace_refs_after_prose(prompt)


def test_each_swarm_member_is_checked() -> None:
    leading = xp("lead", "+sase do x\n---\n+bob-cli do y")
    mixed = xp("mixed", "+sase do x\n---\nReview how +bob-cli does it")
    inherited = xp("inherited", "do x\n---\ndo y")
    with patch_catalog({m.name: m for m in (leading, mixed, inherited)}):
        reject_workspace_refs_after_prose("#lead")
        reject_workspace_refs_after_prose("+sase #inherited")
        for prompt in ("#mixed", "#gh:sase #mixed"):
            with pytest.raises(LaunchRequestError, match=r"`\+bob-cli` comes after"):
                reject_workspace_refs_after_prose(prompt)
