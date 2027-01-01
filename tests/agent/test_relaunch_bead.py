"""An agent that a person edits and relaunches in the TUI keeps its launch bead and role."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.bead_cancel import CanceledBead, canceled_launches, covering_cancels
from sase.agent.launch_bead import (
    launch_bead_env,
    launch_bead_fields_from_env,
)
from sase.axe.queue_weight_stamp import (
    SASE_QUEUE_ROLES_ENV,
    SASE_QUEUE_WEIGHT_ROLE_ENV,
    queue_weight_role_env,
)
from sase.agent.names import allocate_retry_name, retry_source_name
from sase.agent.relaunch_prompt import (
    prepare_kill_and_edit_prompt,
    rewrite_retry_prompt_name,
)
from sase.bead.changes.origin import bead_event_origin
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._force_reuse_launch_seam_helpers import run_authorized_launch_query
from tests._queue_role_weight_helpers import PHASE, RELAUNCHED_ROLES, STAMP

CLAN = "research.sase-9"
CLD = f"{CLAN}.cld"

Env = dict[str, str] | None
Relaunch = Callable[..., list[Env] | None]


@pytest.fixture(name="relaunch")
def tui_relaunch(world: CancelWorld, monkeypatch: pytest.MonkeyPatch) -> Relaunch:
    """Return a function that launches a prompt the way the TUI does.

    It returns the environments that the launcher got for the prompt's segments.
    """

    def wipe(_names: list[str]) -> None:
        # The real one deletes the metadata of the agents it replaces.
        for directory in world._turns:
            shutil.rmtree(directory)

    def run(prompt: str, **extra_payload: Any) -> list[Env] | None:
        with bead_event_origin("human"):
            _wipe, launch, *_rest = run_authorized_launch_query(
                prompt, monkeypatch, wipe_side_effect=wipe, extra_payload=extra_payload
            )
        launch.assert_called_once()
        envs: list[Env] | None = launch.call_args.kwargs.get("segment_extra_env")
        return envs

    return run


def _member(world: CancelWorld, name: str, bead_id: str | None, **meta: Any) -> None:
    """Write a killed swarm member, which names no bead in its own prompt."""
    world.turn(bead_id, name=name, **{"agent_clan": CLAN, **meta})


def _killed(role: str) -> str:
    """Return what the TUI makes of the prompt of the member it just killed."""
    prompt = f"%id({role}, clan={CLAN})\nLook into it"
    return prepare_kill_and_edit_prompt(prompt, f"{CLAN}.{role}")


def _retry(of: str, *taken: str) -> str:
    """Return what the TUI makes of the prompt of the member it retries."""
    return rewrite_retry_prompt_name(
        f"%id({of.removeprefix(f'{CLAN}.')}, clan={CLAN})\nLook into it",
        allocate_retry_name(of, reserved=set(taken)),
        current_agent_name=of,
    )


MAKE_PROMPT = [
    pytest.param(lambda: _killed("cld"), id="kill-and-edit"),
    pytest.param(lambda: _retry(CLD), id="retry-and-edit"),
]


def _cancel_over(world: CancelWorld, env: Env) -> CanceledBead | None:
    """Return the cancel that stops an agent launched with *env*."""
    launched: Mapping[str, str] = launch_bead_fields_from_env(env or {})
    return covering_cancels(world.store.beads_dir, {"new": launched}).get("new")


def test_a_killed_swarm_member_keeps_its_bead(
    world: CancelWorld, relaunch: Relaunch
) -> None:
    task = world.task()
    _member(world, CLD, task)
    assert relaunch(_killed("cld")) == [launch_bead_env(task)]


def test_each_member_of_one_prompt_keeps_its_own_bead(
    world: CancelWorld, relaunch: Relaunch
) -> None:
    first, second = world.task(), world.task()
    _member(world, CLD, first)
    _member(world, f"{CLAN}.cdx", second)
    prompt = "\n---\n".join(
        [_killed("cld"), "%id:helper\nSomething new", _killed("cdx"), _retry(CLD)]
    )
    assert relaunch(prompt) == [
        launch_bead_env(first),
        None,
        launch_bead_env(second),
        launch_bead_env(first),
    ]


def test_a_retry_and_a_retry_of_it_keep_the_bead(
    world: CancelWorld, relaunch: Relaunch
) -> None:
    task = world.task()
    _member(world, CLD, task)
    again = _retry(CLD, f"{CLD}.r0")
    assert again.startswith(f"%id(cld.r1, clan={CLAN})")
    assert relaunch(again) == [launch_bead_env(task)]

    other = world.task()
    _member(world, f"{CLD}.r1", other)
    assert relaunch(_retry(f"{CLD}.r1")) == [launch_bead_env(other)]


@pytest.mark.parametrize("retry", [False, True])
def test_a_session_member_keeps_its_bead(
    world: CancelWorld, relaunch: Relaunch, retry: bool
) -> None:
    """Its prompt names the session and not the clan that the session is in."""
    task = world.task()
    _member(world, f"{CLAN}.plan--code", task, workflow_name=f"{CLAN}.plan")
    prompt = (
        _retry(f"{CLAN}.plan")
        if retry
        else prepare_kill_and_edit_prompt(
            "Implement it",
            f"{CLAN}.plan--code",
            agent_session_name=f"{CLAN}.plan",
            role_suffix="--code",
        )
    )
    assert relaunch(prompt) == [launch_bead_env(task)]


def test_launch_units_get_their_own_beads(
    world: CancelWorld, relaunch: Relaunch
) -> None:
    """The launcher refuses a list that does not match the units it was given."""
    task = world.task()
    _member(world, CLD, task)
    prompts = ["%id:helper\nSomething new", _retry(CLD), "%id:other\nMore"]
    units = [
        {"prompt": prompt, "template_group": None, "swarm_macros": []}
        for prompt in prompts
    ]
    assert relaunch("#swarm", launch_units=units) == [None, launch_bead_env(task), None]


@pytest.mark.parametrize("make_prompt", MAKE_PROMPT)
def test_a_relaunch_after_the_cancel_runs(
    world: CancelWorld, relaunch: Relaunch, make_prompt: Callable[[], str]
) -> None:
    task = world.task()
    _member(world, CLD, task)
    event = world.cancel(task)
    envs = relaunch(make_prompt())
    assert envs == [launch_bead_env(task, event)]
    fields = launch_bead_fields_from_env(envs[0] or {})
    assert canceled_launches(PROJECT, {"new": fields}) == {}
    assert _cancel_over(world, envs[0]) is None


@pytest.mark.parametrize("make_prompt", MAKE_PROMPT)
def test_a_cancel_after_the_relaunch_stops_it(
    world: CancelWorld, relaunch: Relaunch, make_prompt: Callable[[], str]
) -> None:
    task = world.task()
    _member(world, CLD, task)
    envs = relaunch(make_prompt())
    event = world.cancel(task)
    assert envs is not None
    assert _cancel_over(world, envs[0]) == CanceledBead(task, task, event)


@pytest.mark.parametrize(
    "prompt",
    [
        pytest.param(f"%id(cld.r0, clan={CLAN}, bead=sase-1)\nGo", id="names-a-bead"),
        pytest.param("%id(cld.r0, clan=other)\nGo", id="unknown-agent"),
        pytest.param(f"%id:{CLD}.r0\nGo", id="no-clan"),
        pytest.param(f"%id(cld, clan={CLAN})\nGo", id="not-a-relaunch"),
        pytest.param(f"%id(new, session={CLAN}.plan)\nGo", id="new-session-member"),
        pytest.param(f"%id(cdx.r0, clan={CLAN})\nGo", id="had-no-bead"),
        pytest.param("Go", id="no-name"),
    ],
)
def test_other_launches_get_no_bead(
    world: CancelWorld, relaunch: Relaunch, prompt: str
) -> None:
    _member(world, CLD, world.task())
    _member(world, f"{CLAN}.cdx", None)
    assert relaunch(prompt) is None


def test_an_agent_taken_into_another_clan_loses_the_bead(
    world: CancelWorld, relaunch: Relaunch
) -> None:
    _member(world, "other.cld", world.task())
    assert relaunch("%id(!cld, clan=other)\nGo") == [None]


# --- The queue weight role ---------------------------------------------------


def _role_env(role: str | None) -> Env:
    return queue_weight_role_env(role) if role else None


@pytest.mark.parametrize("make_prompt", MAKE_PROMPT)
@pytest.mark.parametrize("case", RELAUNCHED_ROLES)
def test_a_relaunched_agent_keeps_its_weight_role(
    world: CancelWorld,
    relaunch: Relaunch,
    make_prompt: Callable[[], str],
    case: str,
) -> None:
    meta, role = RELAUNCHED_ROLES[case]
    _member(world, CLD, None, **meta)
    [env] = relaunch(make_prompt()) or [None]
    assert (env or None) == _role_env(role)


@pytest.mark.parametrize(
    "prompt",
    [
        pytest.param(f"%id:!{CLD}\nGo", id="left-its-clan"),
        pytest.param(f"%id(!{CLD}, bead=sase-1)\nGo", id="names-a-bead"),
    ],
)
def test_an_agent_keeps_its_role_but_not_its_bead_outside_the_clan(
    world: CancelWorld, relaunch: Relaunch, prompt: str
) -> None:
    _member(world, CLD, world.task(), **PHASE, **STAMP)
    [env] = relaunch(prompt) or [None]
    assert env is not None
    assert env[SASE_QUEUE_WEIGHT_ROLE_ENV] == "worker"
    assert launch_bead_fields_from_env(env) == {}


@pytest.mark.parametrize(
    ("root", "role"), [(PHASE, None), ({**PHASE, **STAMP}, "worker")]
)
def test_a_relaunched_session_starts_over_as_its_first_turn(
    world: CancelWorld, relaunch: Relaunch, root: dict[str, Any], role: str | None
) -> None:
    """The prompt is the planner's, although the session's latest turn coded."""
    name = f"{CLAN}.1"
    first = world.turn(name=f"{name}--plan", workflow_name=name, **root)
    second = world.turn(
        name=f"{name}--1",
        workflow_name=name,
        parent_timestamp=Path(first).name,
    )
    world.turn(
        name=f"{name}--code",
        workflow_name=name,
        agent_session_role="code",
        queue_weight_role="coder",
        parent_timestamp=Path(second).name,
    )
    prompt = prepare_kill_and_edit_prompt(
        f"%id:{name}\nPlan it",
        f"{name}--plan",
        agent_session_name=name,
        role_suffix="--plan",
        is_agent_session_root=True,
    )
    [env] = relaunch(prompt) or [None]
    assert (env or None) == _role_env(role)


def test_a_relaunched_coder_is_still_a_coder(
    world: CancelWorld, relaunch: Relaunch
) -> None:
    name = f"{CLAN}.1"
    first = world.turn(name=f"{name}--plan", workflow_name=name, **PHASE)
    world.turn(
        name=f"{name}--code",
        workflow_name=name,
        agent_session_role="code",
        parent_timestamp=Path(first).name,
    )
    prompt = prepare_kill_and_edit_prompt(
        "Implement it",
        f"{name}--code",
        agent_session_name=name,
        role_suffix="--code",
    )
    assert relaunch(prompt) == [_role_env("worker")]


@pytest.mark.parametrize("edited", ["Implement it", "%q(6, role=worker)\nImplement it"])
def test_a_relaunched_coder_keeps_the_line_of_its_session(
    world: CancelWorld, relaunch: Relaunch, edited: str
) -> None:
    name = f"{CLAN}.1"
    first = world.turn(name=f"{name}--plan", workflow_name=name, **PHASE)
    coder = world.turn(
        name=f"{name}--code",
        workflow_name=name,
        agent_session_role="code",
        parent_timestamp=Path(first).name,
        queue_roles={"worker": {"queue_capacity": 20}},
    )
    (Path(coder) / "raw_prompt.md").write_text("Implement it", encoding="utf-8")
    prompt = prepare_kill_and_edit_prompt(
        edited, f"{name}--code", agent_session_name=name, role_suffix="--code"
    )
    [env] = relaunch(prompt) or [None]
    assert env is not None
    # A value that the edited prompt sets wins over it in the new agent.
    assert json.loads(env[SASE_QUEUE_ROLES_ENV]) == {"worker": {"queue_capacity": 20}}


def test_a_line_removed_from_the_edited_prompt_stays_removed(
    world: CancelWorld, relaunch: Relaunch
) -> None:
    name = f"{CLAN}.1"
    first = world.turn(
        name=f"{name}--plan",
        workflow_name=name,
        queue_roles={"worker": {"queue_capacity": 20}},
    )
    (Path(first) / "raw_prompt.md").write_text(
        f"%id:{name} %q(20, role=worker)\nPlan it", encoding="utf-8"
    )
    world.turn(
        name=f"{name}--code",
        workflow_name=name,
        agent_session_role="code",
        parent_timestamp=Path(first).name,
        queue_roles={"worker": {"queue_capacity": 20}},
    )
    prompt = prepare_kill_and_edit_prompt(
        f"%id:{name}\nPlan it",
        f"{name}--plan",
        agent_session_name=name,
        role_suffix="--plan",
        is_agent_session_root=True,
    )
    [env] = relaunch(prompt) or [None]
    assert SASE_QUEUE_ROLES_ENV not in (env or {})


def test_a_failing_lookup_is_logged_and_does_not_stop_the_launch(
    world: CancelWorld, relaunch: Relaunch, caplog: pytest.LogCaptureFixture
) -> None:
    _member(world, CLD, world.task())
    with patch("sase.agent.names.find_named_agent", side_effect=RuntimeError("index")):
        assert relaunch(_killed("cld")) == [None]
    assert "Could not find the launch bead of a relaunched agent" in caplog.text


def test_a_retry_name_gives_back_the_agent_it_came_from() -> None:
    taken: set[str] = set()
    # Letters follow the digits, and the allocator spells them with a dash.
    names = [allocate_retry_name("foo.r0", reserved=taken) for _ in range(40)]
    assert {"foo.r0.r9", "foo.r0.r-a", "foo.r0.r00"} <= set(names)
    assert {retry_source_name(name) for name in names} == {"foo.r0"}
    for other in ("foo", "foo.review", "r0", "sase-9.2"):
        assert retry_source_name(other) is None
