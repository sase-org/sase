"""Side-by-side project tags behave the same on every path that launches."""

from __future__ import annotations

import argparse
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from sase.agent.launch_request_planning import (
    build_preview_plan,
    expand_prompt_for_typed_launch,
)
from sase.agent.launch_request_types import LaunchRequestError
from sase.agent.launch_slots import plan_launch_slots
from sase.macro._exceptions import DirectiveError
from sase.project_tags import ProjectTagError
from tests._stubbed_launch_helpers import (
    isolate_launch_home,
    macro_catalog,
    stubbed_launch,
)

BOB = "#gh:gh_bobs-org__bob-cli"
SASE = "#gh:sase"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_launch_home(monkeypatch, tmp_path)


@pytest.fixture
def launched() -> Iterator[list[str]]:
    with stubbed_launch() as prompts:
        yield prompts


def _launch(
    prompt: str, home: Path, monkeypatch: pytest.MonkeyPatch, launched: list[str]
) -> list[tuple[str, str | None]]:
    """Launch *prompt* from a fresh home, returning each agent's prompt and name."""
    from sase.agent.launcher import launch_agents_from_cwd

    isolate_launch_home(monkeypatch, home)
    launched.clear()
    with macro_catalog():
        planned = plan_launch_slots(prompt)
        results = launch_agents_from_cwd(prompt, origin="generated")
    assert planned.agent_count == len(results) == len(launched)
    return [
        (_untimed(text), result.agent_name and _untimed(result.agent_name))
        for text, result in zip(launched, results, strict=True)
    ]


def _untimed(text: str) -> str:
    """Drop the launch time that swarm agent names hold."""
    return re.sub(r"\d{6}\.\d{6}", "<time>", text)


# --- Two spellings, one launch -------------------------------------------------


@pytest.mark.parametrize(
    ("template", "count"),
    [
        ("{} do x", 2),
        ("%auto {} do x", 2),
        ("%m:%{{opus | sonnet}} {} do x", 4),
        ("%{{%m:opus | %m:sonnet}} {} do x", 4),
        ("%r:3 {} do x", 6),
        ("%id:audit {} do x", 2),
        ("%id:audit %r:2 {} do x", 4),
        ("%wait:foo {} do x", 2),
        ("%id(foo.a, clan=foo) {} do x", 2),
        ("{} #pr:foo do x", 2),
        ("{} %{{a | b}} do x", 4),
        ("{} #crew: foo", 4),
        ("{} do x\n---\n+home do y", 3),
        ("do y\n---\n%wait:foo {} do x", 3),
    ],
)
def test_side_by_side_tags_launch_like_a_group(
    template: str,
    count: int,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    launched: list[str],
) -> None:
    cluster, group = (
        _launch(template.format(target), tmp_path / name, monkeypatch, launched)
        for name, target in (
            ("cluster", "+bob-cli +sase"),
            ("group", "%{+bob-cli | +sase}"),
        )
    )

    assert cluster == group
    assert len(cluster) == count
    per_project = [
        sum(ref in prompt for prompt, _name in cluster) for ref in (BOB, SASE)
    ]
    assert per_project[0] == per_project[1] > 0


def test_agents_are_named_by_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, launched: list[str]
) -> None:
    assert _launch("%id:audit +bob-cli +sase x", tmp_path, monkeypatch, launched) == [
        (f"%id:audit.bob_cli\n {BOB} x", "audit.bob_cli"),
        (f"%id:audit.sase\n {SASE} x", "audit.sase"),
    ]


def test_bare_wait_after_project_cluster_waits_for_every_project_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, launched: list[str]
) -> None:
    rows = _launch(
        "%id:audit +bob-cli +sase review\n---\n%wait\nsummarize",
        tmp_path,
        monkeypatch,
        launched,
    )

    assert rows[0][1] == "audit.bob_cli"
    assert rows[1][1] == "audit.sase"
    assert rows[2][0].startswith("%wait(audit.bob_cli, audit.sase)\n")


def test_bare_wait_after_project_split_macro_swarm_waits_for_every_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, launched: list[str]
) -> None:
    from sase.agent.launcher import launch_agents_from_cwd
    from sase.macro.models import InputArg, InputType
    from tests._macro_swarm_helpers import xp

    named_crew = xp(
        "named_crew",
        "%id:{@c}.plan Plan {{ task }}\n---\n%id:{@c}.build %wait Build {{ task }}",
        inputs=[InputArg(name="task", type=InputType.TEXT)],
    )
    isolate_launch_home(monkeypatch, tmp_path)
    launched.clear()
    with macro_catalog(named_crew):
        results = launch_agents_from_cwd(
            "+bob-cli +sase #named_crew: login\n---\n%wait\nsummarize",
            origin="generated",
        )

    prior_names = [result.agent_name for result in results[:-1] if result.agent_name]
    assert len(prior_names) == 4
    assert launched[1].startswith(f"%id:{prior_names[1].split('.')[0]}.build") or (
        f"%wait:{prior_names[0]}" in launched[1]
    )
    assert f"%wait:{prior_names[0]}" in launched[1]
    assert f"%wait:{prior_names[2]}" in launched[3]
    assert launched[-1].startswith(f"%wait({', '.join(prior_names)})\n")


# --- Groups with names or without spaces ---------------------------------------


@pytest.mark.parametrize(
    ("group", "names"),
    [
        ("%{+bob-cli|+sase}", ("bob_cli", "sase")),
        ("%{ +bob-cli |+sase }", ("bob_cli", "sase")),
        ("%{old=+bob-cli | new=+sase}", ("old", "new")),
        ("%{old=+bob-cli|new=+sase}", ("old", "new")),
        ("%{old=#gh:gh_bobs-org__bob-cli|new=#gh:sase}", ("old", "new")),
    ],
)
@pytest.mark.parametrize(
    "template", ["{} do x", "%auto {} do x", "%r:2 {} do x", "do y\n---\n{} do x"]
)
def test_every_group_spelling_launches_in_its_projects(
    template: str, group: str, names: tuple[str, str]
) -> None:
    plain = plan_launch_slots(template.format("%{+bob-cli | +sase}"))
    plan = plan_launch_slots(template.format(group))

    assert plan.workspaces == plain.workspaces
    assert [slot.workspace_label for slot in plan.slots] == [
        slot.workspace_label for slot in plain.slots
    ]
    expected = [
        slot.prompt.replace("@.bob_cli\n", f"@.{names[0]}\n").replace(
            "@.sase\n", f"@.{names[1]}\n"
        )
        for slot in plain.slots
    ]
    assert [slot.prompt for slot in plan.slots] == expected


@pytest.mark.parametrize(
    ("prompt", "workspaces"),
    [
        ("%alt(+bob-cli, +sase) do x", ["+bob-cli", "+sase"]),
        ("%alt(old=+bob-cli, new=+sase) do x", ["+bob-cli", "+sase"]),
        ("%{+bob-cli | nothing} do x", ["+bob-cli", "+home"]),
        ("%{a=+bob-cli|b=nothing} do x", ["+bob-cli", "+home"]),
        ("%{nothing | +bob-cli} do x", ["+home", "+bob-cli"]),
        ("%{+bob-cli} do x", ["+bob-cli", "+home"]),
        ("%{go %{+bob-cli|+sase} | stay} now", ["+bob-cli", "+sase", "+home"]),
        # These groups share names, so they vary together.
        ("%{x=+bob-cli | y=fast} %{x=slow | y=+sase} go", ["+bob-cli", "+sase"]),
    ],
)
def test_each_branch_starts_in_its_own_project_or_in_home(
    prompt: str, workspaces: list[str], launched: list[str]
) -> None:
    from sase.agent.launcher import launch_agents_from_cwd

    plan = plan_launch_slots(prompt)
    assert [slot.workspace_label for slot in plan.slots] == workspaces
    for slot in plan.slots:
        refs = re.findall(r"#(?:gh|git):\S+", slot.prompt)
        assert refs == [slot.workspace_ref], slot.prompt

    launch_agents_from_cwd(prompt, origin="generated")
    assert launched == [slot.prompt for slot in plan.slots]


# --- Errors stop every path ----------------------------------------------------

_ERRORS = [
    ("+sase port the retry logic from +bob-cli", "side by side at the start"),
    ("+bob-cli +ssae do x", r"Unknown project tag \+ssae .* Did you mean \+sase"),
    ("+sase +SASE do x", "names the same project"),
    ("+sase #gh:my_pr do x", r"`%\{\+sase \| #gh:my_pr\}`"),
    ("+sase %{+bob-cli | +home} do x", "Use one form, not both"),
    ("%{+sase +bob-cli | +home} do x", r"its own branch: `\+sase \| \+bob-cli`"),
    ("+bob-cli, +sase do x", r"not commas: `\+bob-cli \+sase`"),
    # The same mistakes in groups with names or parentheses.
    ("%{old=+ssae | new=+sase} do x", r"Unknown project tag \+ssae"),
    ("%alt(+ssae, +sase) do x", r"Unknown project tag \+ssae"),
    ("+home %{old=+bob-cli | new=+sase} do x", "Use one form, not both"),
    ("+home %alt(+bob-cli, +sase) do x", "Use one form, not both"),
    ("%{old=+bob-cli +home | new=+sase} do x", "its own branch"),
]
_error_rows = pytest.mark.parametrize(("prompt", "message"), _ERRORS)


@_error_rows
def test_sase_run_reports_the_error(
    prompt: str,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
    launched: list[str],
) -> None:
    from sase.main.query_handler._launch import launch_query

    emitted: list[dict[str, Any]] = []
    failed = MagicMock()
    monkeypatch.setattr(
        "sase.ops.commands.run.emit_run_launch_result",
        lambda **kwargs: emitted.append(kwargs),
    )
    monkeypatch.setattr("sase.history.prompt.record_failed_launch_prompt", failed)
    with pytest.raises(SystemExit) as exit_info:
        launch_query(prompt)

    assert exit_info.value.code == 1
    (result,) = emitted
    assert result["success"] is False
    assert re.search(message, result["message"])
    # The prompt stays recoverable as typed, and nothing started.
    assert failed.call_args.args == (prompt,)
    assert launched == []


@_error_rows
def test_the_composer_keeps_the_draft(
    prompt: str, message: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sase.project_tags.catalog as tag_catalog
    from sase.ace.tui.actions.agent_workflow._launch_prompt_inputs import (
        LaunchPromptInputMixin,
    )

    warm = tag_catalog.load_project_tag_catalog()
    monkeypatch.setattr(tag_catalog, "_CATALOG_CACHE", ("test", warm))
    app = MagicMock(_prompt_context=object())
    accept = MagicMock()

    assert LaunchPromptInputMixin._preflight_project_tags(app, prompt) is False
    app.notify.assert_not_called()
    LaunchPromptInputMixin._recheck_project_tags(app, prompt, None, accept)
    accept.assert_not_called()
    ((shown,), options) = app.notify.call_args
    assert re.search(message, shown)
    assert options == {"severity": "error"}


@_error_rows
def test_the_approval_preview_refuses(prompt: str, message: str) -> None:
    with pytest.raises(LaunchRequestError, match=message):
        build_preview_plan(prompt)


@_error_rows
@pytest.mark.parametrize("typed", ["", "%if::\n```bash\ntrue\n```\n"])
def test_typed_expansion_refuses(prompt: str, message: str, typed: str) -> None:
    with pytest.raises(ProjectTagError, match=message):
        expand_prompt_for_typed_launch(f"{typed}{prompt}")


def test_a_direct_typed_launch_reports_a_bad_tag() -> None:
    from sase.agent.direct_typed_launch import dispatch_direct_typed_launch

    with (
        patch("sase.agent.launch_admission.dispatch_typed_launch_request") as dispatch,
        pytest.raises(LaunchRequestError, match=r"Unknown project tag \+ssae"),
    ):
        dispatch_direct_typed_launch(
            '+ssae %proc("make", cwd=/tmp)', source_surface="cli"
        )
    dispatch.assert_not_called()


# --- A session continues one agent ---------------------------------------------


@pytest.mark.parametrize(
    ("prompt", "started"),
    [
        ("%id(f1, session=foo) +bob-cli +sase do x", "2 agents"),
        ("%id(@, session=foo) %m:%{opus | sonnet} +sase +home x", "4 agents"),
        ("%id(f1, session=foo) %{a | b} do x", "2 agents"),
        ("%r:2 %id(f1, session=foo) +bob-cli +sase do x", "agents in 2 projects"),
        ("%id(f1, session=foo) +bob-cli +sase #crew: foo", "agents in 2 projects"),
    ],
)
def test_a_session_cannot_fan_out(
    prompt: str, started: str, launched: list[str]
) -> None:
    from sase.agent.launcher import launch_agents_from_cwd

    message = f"session=foo.* continues one agent, .* would start {started}"
    with macro_catalog():
        with pytest.raises(DirectiveError, match=message):
            plan_launch_slots(prompt)
        with pytest.raises(DirectiveError, match=message):
            launch_agents_from_cwd(prompt, origin="generated")
    assert launched == []


def test_a_session_still_takes_one_agent() -> None:
    plan = plan_launch_slots("%id(f1, session=foo) +sase do x")

    assert [slot.prompt for slot in plan.slots] == [f"%id(f1, session=foo) {SASE} do x"]


# --- Replay --------------------------------------------------------------------


@pytest.mark.parametrize(
    "stored",
    [
        "+sase do the thing",
        "+sase +home do the thing",
        "%{a=+sase|b=+home} do the thing",
    ],
)
def test_replaying_a_cancelled_prompt_elsewhere_starts_one_agent(
    stored: str,
    tmp_path: Path,
    launched: list[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.history.prompt import list_prompt_records
    from sase.history.prompt_store import PromptEntry, save_prompt_history
    from sase.prompt.cli_run import handle_prompt_run

    history_file = tmp_path / "prompt_history.json"

    monkeypatch.setattr(
        "sase.ops.commands.run.emit_run_launch_result", lambda **_kwargs: None
    )
    with patch("sase.history.prompt_store._PROMPT_HISTORY_FILE", history_file):
        save_prompt_history(
            [
                PromptEntry(
                    text=stored,
                    timestamp="260603_000000",
                    last_used="260603_000000",
                    cancelled=True,
                )
            ]
        )
        (record,) = list_prompt_records(include_cancelled=True)
        assert record.cancelled
        with pytest.raises(SystemExit) as exit_info:
            handle_prompt_run(
                argparse.Namespace(id=record.id, prefix="+bob-cli", edit=False)
            )

    assert exit_info.value.code == 0
    assert launched == [f"{BOB} do the thing"]
