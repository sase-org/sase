"""``%queue(..., role=...)`` lines before a swarm reach every member of it."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.macro._exceptions import DirectiveError
from sase.macro.directives import extract_prompt_directives
from sase.macro.models import Macro
from sase.macro.queue_role_lines import add_queue_role_lines, take_queue_role_lines
from tests._macro_swarm_helpers import (
    expand_macro_swarms,
    patch_catalog,
    patch_vcs_patterns,
    xp,
)
from tests._queue_role_weight_helpers import attach_plan, boot_turn, read_turn
from tests._role_request_helpers import weight_and_role, worker_machine
from tests.test_bead._work_sase_swarm_helpers import (
    compile_swarm,
    install_swarm_fixture,  # noqa: F401 (registers the install_swarm fixture)
)

LINE = "%q(20, role=worker)"
SAVED = {"worker": {"queue_capacity": 20}}

CATALOG = {
    "a": xp("a", "%id:a1 a1\n---\n%id:a2 a2"),
    "b": xp("b", "b1\n---\nb2"),
    "outer": xp("outer", "o1\n---\n#a\n---\nGo on with #b"),
    "own": xp("own", "w1\n---\n%q(30, role=worker) w2"),
    "other": xp("other", "x1\n---\n%q(p=3, role=worker) %q:4 x2"),
    "procs": xp("procs", '%proc("true")\n---\np2'),
    "empty": xp("empty", "{{ '' }}\n---\n"),
}


def _expand(prompt: str) -> list[str]:
    with patch_catalog(CATALOG), patch_vcs_patterns():
        return expand_macro_swarms([prompt])


def _roles(prompt: str) -> dict[str, Any]:
    return dict(extract_prompt_directives(prompt)[1].queue_roles)


# -- taking the lines out and adding them back ---------------------------------


def test_only_live_role_lines_are_taken_as_written() -> None:
    body = (
        "Do it\n```\n%q(1, role=worker)\n```\n"
        "%macros_enabled:false\n%q(2, role=worker)\n%macros_enabled:true"
    )
    text = f"%q:7 {LINE} %m:opus\n%queue(\n  p=5, role=planner)\n{body}"
    rest, lines = take_queue_role_lines(text)
    assert rest == f"%q:7 %m:opus\n{body}"
    assert lines == (LINE, "%queue(\n  p=5, role=planner)")
    assert _roles(add_queue_role_lines(rest, lines)) == _roles(text)


def test_a_text_without_role_lines_comes_back_unchanged() -> None:
    text = "%q:7  %q(p=1)\nPlay a role=worker in %queue"
    assert take_queue_role_lines(text) == (text, ())
    assert add_queue_role_lines(text, ()) == text


def test_the_lines_go_below_frontmatter() -> None:
    assert add_queue_role_lines("---\na: 1\n---\nGo", [LINE]) == (
        f"---\na: 1\n---\n{LINE}\nGo"
    )


# -- the three expansions ------------------------------------------------------


@pytest.mark.parametrize(
    ("call", "members"),
    [
        ("%q:7 {line} #a", 2),
        ("%q:7 {line} #gh:sase #a", 2),
        ("%q:7 {line} Use #a now", 2),
        ("%q:7 {line} Use #a then #b", 4),
        # A swarm inside a swarm, alone in its member and within its text.
        ("%q:7 {line} #outer", 5),
        ("%q:7 {line} Use #outer now", 5),
    ],
)
def test_each_member_gets_the_line_once_and_nothing_else(
    call: str, members: int
) -> None:
    first, *rest = out = _expand(call.format(line=LINE))
    assert len(out) == members
    for prompt in out:
        assert prompt.count("role=worker") == 1
        assert _roles(prompt) == SAVED
    assert extract_prompt_directives(first)[1].queue_capacity == 7
    for prompt in rest:
        assert extract_prompt_directives(prompt)[1].queue_capacity is None


def test_a_swarm_without_a_line_expands_as_before() -> None:
    assert _expand("%q:7 Use #a then #b") == [
        "%q:7 Use %id:a1 a1",
        "%id:a2 a2",
        "b1",
        "b2",
    ]


def test_a_line_between_two_swarms_is_for_the_second_one() -> None:
    out = _expand("Use #a then %q(5, role=worker) #b")
    assert [_roles(prompt) for prompt in out] == [
        {},
        {},
        {"worker": {"queue_capacity": 5}},
        {"worker": {"queue_capacity": 5}},
    ]


def test_an_empty_first_swarm_does_not_lose_the_line() -> None:
    assert [_roles(prompt) for prompt in _expand(f"{LINE} #empty and #b")] == [
        SAVED,
        SAVED,
    ]


def test_a_member_adds_its_own_values_but_cannot_repeat_one() -> None:
    _first, second = _expand(f"{LINE} #other")
    assert _roles(second) == {"worker": {"queue_capacity": 20, "priority": 3}}
    _first, second = _expand(f"{LINE} #own")
    with pytest.raises(DirectiveError, match="capacity"):
        extract_prompt_directives(second)


@pytest.mark.parametrize("call", ["{line} #procs", "{line} Use #b and #procs"])
def test_a_proc_member_gets_no_line(call: str) -> None:
    *_others, proc, agent = _expand(call.format(line=LINE))
    assert extract_prompt_directives(proc)[1].proc_code is not None
    assert "role=" not in proc
    assert _roles(agent) == SAVED


# -- the planner of a swarm ----------------------------------------------------


@pytest.fixture(name="home")
def sase_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(path))
    return path


def _assert_the_coder_follows(home: Path, planner_prompt: str) -> None:
    with worker_machine(40):
        root = boot_turn(
            home, "20261229120000", prompt=f"%role:planner\n{planner_prompt}"
        )
        coder = boot_turn(home, "20261229120200", plan=attach_plan(root, role="code"))
    assert weight_and_role(root)[2] == "planner"
    assert "queue_capacity" not in read_turn(root)
    assert weight_and_role(coder)[2] == "worker"
    assert read_turn(coder)["queue_roles"] == SAVED


def test_the_line_reaches_the_coder_of_a_swarms_planner(home: Path) -> None:
    *_others, planner = _expand(f"%q:7 {LINE} #a")
    _assert_the_coder_follows(home, planner)


def test_a_task_swarm_hands_the_line_to_every_member(
    home: Path, install_swarm: Callable[[Macro], None]
) -> None:
    plan = compile_swarm(
        f"%q(p=7) {LINE} #deep_dive(linker=true, plan=true):: Compare options"
    ).swarm_plan
    parsed = [
        extract_prompt_directives(segment, strip_disabled_markers=False)[1]
        for segment in plan.segments
    ]
    assert [dict(directives.queue_roles) for directives in parsed] == [SAVED] * 4
    assert [directives.wait_priority for directives in parsed] == [7, None, None, None]
    assert plan.segment_names[3].endswith(".plan")
    _assert_the_coder_follows(home, plan.segments[3])
