"""One ``%urgency`` level through swarms, new attempts and everything they start."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.agent.hijack.recover_target import conflicting_launch_directives
from sase.axe.queue_weight_stamp import (
    SASE_QUEUE_ROLES_ENV,
    SASE_URGENCY_ENV,
    consume_queue_roles_env,
    consume_urgency_env,
    relaunch_queue_weight_role_env,
)
from sase.core.runner_slots import resolve_turn_queue_weight
from sase.core.runner_slots.urgency import (
    read_urgency_level,
    turn_urgency,
    urgency_state,
)
from sase.macro._exceptions import DirectiveError
from sase.macro.directives import extract_prompt_directives
from sase.macro.models import Macro
from sase.macro.queue_role_lines import add_job_lines, take_job_lines
from tests._macro_swarm_helpers import (
    expand_macro_swarms,
    patch_catalog,
    patch_vcs_patterns,
    xp,
)
from tests._queue_role_weight_helpers import (
    attach_plan,
    boot_turn,
    planner,
    read_turn,
)
from tests._urgency_helpers import UrgentMachine, worker
from tests.test_bead._work_sase_swarm_helpers import (
    compile_swarm,
    install_swarm_fixture,  # noqa: F401 (registers the install_swarm fixture)
)
from tests.test_launch_bead import _restarted_env, _write_meta

ROOT = "20261229120000"
CODER = "20261229120200"
LINE = "%q(p=3, role=worker)"
ROLES = {"worker": {"priority": 3}}
TYPED = {"urgency_level": 2, "urgency_source": "typed"}
JOB = {"urgency_level": 5, "urgency_source": "job"}
CODER_META = {"name": "s--code", "agent_role": "worker", "queue_roles": ROLES, **TYPED}

CATALOG = {
    "a": xp("a", "%id:a1 a1\n---\n%id:a2 a2"),
    "b": xp("b", "b1\n---\nb2"),
    "outer": xp("outer", "o1\n---\n#a\n---\nGo on with #b"),
    "same": xp("same", "s1\n---\n%u:2 s2"),
    "other": xp("other", "x1\n---\n%u:4 x2"),
    "procs": xp("procs", '%proc("true")\n---\np2'),
}


@pytest.fixture(autouse=True)
def urgent(monkeypatch: pytest.MonkeyPatch) -> UrgentMachine:
    return UrgentMachine(monkeypatch)


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(path))
    for name in (SASE_QUEUE_ROLES_ENV, SASE_URGENCY_ENV):
        monkeypatch.delenv(name, raising=False)
    return path


def _expand(prompt: str) -> list[str]:
    with patch_catalog(CATALOG), patch_vcs_patterns():
        return expand_macro_swarms([prompt])


def _level(prompt: str) -> int | None:
    return extract_prompt_directives(prompt)[1].urgency_level


def _assert_follows(turn: Path, *, level: int = 2) -> None:
    """Check the limit that the turn in *turn* is admitted with.

    The level sets the capacity, and the role line sets the priority.
    """
    meta = read_turn(turn)
    state = urgency_state()
    assert state is not None
    found = resolve_turn_queue_weight(
        predecessor=None,
        turn_role=meta["agent_role"],
        project="proj",
        queue_roles=meta.get("queue_roles"),
        urgency=turn_urgency(meta, state["table"]),
    )
    assert meta["agent_role"] == "worker"
    assert (found.urgency_level, found.capacity_source) == (level, "urgency")
    assert (found.priority, found.priority_source) == (3, "role_line")
    assert "queue_capacity" not in meta


# -- swarms --------------------------------------------------------------------


def test_only_a_live_level_is_taken_as_written() -> None:
    body = "Do it\n```\n%u:1\n```\n%macros_enabled:false\n%u:4\n%macros_enabled:true"
    text = f"%q:7 %urgency(2) {LINE} %m:opus\n{body}"
    rest, lines = take_job_lines(text)
    assert rest == f"%q:7 %m:opus\n{body}"
    assert lines == ("%urgency(2)", LINE)
    again = extract_prompt_directives(add_job_lines(rest, lines))[1]
    assert (again.urgency_level, dict(again.queue_roles)) == (2, ROLES)


@pytest.mark.parametrize(
    ("call", "members"),
    [
        ("%q:7 {lines} #a", 2),
        ("%q:7 {lines} #gh:sase #a", 2),
        ("%q:7 {lines} Use #a then #b", 4),
        ("%q:7 {lines} #outer", 5),
        ("%q:7 {lines} Use #outer now", 5),
    ],
)
def test_each_member_of_a_swarm_gets_the_level_and_the_line(
    call: str, members: int
) -> None:
    out = _expand(call.format(lines=f"%u:2 {LINE}"))
    assert len(out) == members
    for index, prompt in enumerate(out):
        directives = extract_prompt_directives(prompt)[1]
        assert directives.urgency_level == 2
        assert dict(directives.queue_roles) == ROLES
        assert directives.queue_capacity == (None if index else 7)


def test_a_member_may_repeat_the_level_but_not_name_another() -> None:
    assert [_level(prompt) for prompt in _expand("%u:2 #same")] == [2, 2]
    _first, second = _expand("%u:2 #other")
    with pytest.raises(DirectiveError, match="urgency"):
        extract_prompt_directives(second)


@pytest.mark.parametrize("call", ["%u:2 #procs", "%u:2 Use #b and #procs"])
def test_a_proc_member_gets_no_level(call: str) -> None:
    *_others, proc, agent = _expand(call)
    assert extract_prompt_directives(proc)[1].proc_code is not None
    assert "%u" not in proc
    assert _level(agent) == 2


def test_a_level_reaches_the_coder_of_a_task_swarms_planner(
    home: Path, install_swarm: Callable[[Macro], None]
) -> None:
    plan = compile_swarm(
        f"%u:2 {LINE} #deep_dive(linker=true, plan=true):: Compare options"
    ).swarm_plan
    for segment in plan.segments:
        directives = extract_prompt_directives(segment, strip_disabled_markers=False)[1]
        assert (directives.urgency_level, dict(directives.queue_roles)) == (2, ROLES)
    root = boot_turn(home, ROOT, prompt=f"%role:planner\n{plan.segments[3]}")
    coder = boot_turn(home, CODER, plan=attach_plan(root, role="code"))
    _assert_follows(coder)


# -- sessions ------------------------------------------------------------------


@pytest.mark.parametrize("role", ["code", "q", "monitor", "gate", "pipe"])
def test_every_kind_of_later_turn_keeps_the_level(home: Path, role: str) -> None:
    root = boot_turn(home, ROOT, prompt=f"%role:planner %u:2 {LINE}\nPlan")
    for _ in ("start", "re-exec"):
        turn = boot_turn(
            home, CODER, plan=attach_plan(root, role=role), prompt="%role:worker\nGo"
        )
    _assert_follows(turn)


# -- new attempts --------------------------------------------------------------


def _handed_on(
    env: dict[str, str] | None, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Any]:
    monkeypatch.setenv(SASE_URGENCY_ENV, (env or {})[SASE_URGENCY_ENV])
    level = consume_urgency_env()
    # The next launch of this agent does not see it.
    assert consume_urgency_env() == {}
    return level


@pytest.mark.parametrize("how", ["restart", "retry", "hijack"])
def test_a_new_attempt_at_a_coder_keeps_the_sessions_level(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    from sase.agent.hijack._release_effects import _carry_launch_bead
    from sase.axe.run_agent_retry_spawn import _assignment_retry_env

    held = _write_meta(tmp_path / "held", CODER_META)
    env: dict[str, str] | None
    if how == "restart":
        env = _restarted_env(tmp_path / "restart", CODER_META)
    elif how == "retry":
        env = _assignment_retry_env(str(held), "s--code")
    else:
        plan = SimpleNamespace(segment_envs=[None])
        record = {
            "artifacts_dir": str(held),
            "project_file": str(tmp_path / "proj" / "proj.sase"),
        }
        _carry_launch_bead(record, plan)
        [env] = plan.segment_envs
    told = _handed_on(env, monkeypatch)
    assert told == TYPED
    monkeypatch.setenv(SASE_QUEUE_ROLES_ENV, (env or {})[SASE_QUEUE_ROLES_ENV])
    roles = consume_queue_roles_env()
    _assert_follows(
        boot_turn(home, CODER, role="worker", urgency=told, queue_roles=roles)
    )
    # A re-exec of the new attempt is told nothing.
    _assert_follows(boot_turn(home, CODER, role="worker"))


def test_a_jobs_level_stays_the_jobs_in_a_new_attempt(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    told = _handed_on(relaunch_queue_weight_role_env(JOB), monkeypatch)
    assert told == JOB
    turn = boot_turn(home, CODER, urgency=told)
    assert read_urgency_level(read_turn(turn)) == JOB


def test_a_new_attempt_at_a_jobs_agent_keeps_its_first_level(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The level it was handed wins over what ``job_level`` says now."""
    for name in ("SASE_CHOP_LUMBERJACK", "SASE_CHOP_NAME", "SASE_CHOP_RUN_ID"):
        monkeypatch.setenv(name, "nightly")
    first = boot_turn(home, ROOT)
    again = boot_turn(
        home, CODER, urgency={"urgency_level": 4, "urgency_source": "job"}
    )

    assert read_urgency_level(read_turn(first)) == JOB
    assert read_urgency_level(read_turn(again)) == {**JOB, "urgency_level": 4}


def test_a_level_in_the_new_prompt_wins(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = boot_turn(home, CODER, prompt="%u:4 Go", urgency=TYPED)
    assert read_turn(turn)["urgency_level"] == 4

    # What a replayed prompt said is there to change or remove.
    env = relaunch_queue_weight_role_env(CODER_META, replayed_prompt="%u:2\nPlan")
    assert SASE_URGENCY_ENV not in env
    env = relaunch_queue_weight_role_env(CODER_META, replayed_prompt="%q:3\nPlan")
    assert _handed_on(env, monkeypatch) == TYPED


@pytest.mark.parametrize("raw", ["", "{", "[]", '{"urgency_level": "2"}'])
def test_a_damaged_launch_value_reads_as_no_level(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv(SASE_URGENCY_ENV, raw)
    assert consume_urgency_env() == {}


def test_the_prompt_that_continues_a_hijacked_agent_refuses_a_level() -> None:
    assert conflicting_launch_directives("%u:2 Go on") == ["%urgency level"]


def test_a_coder_outside_the_planners_session_gets_its_level(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.main.plan_direct_approval_launch import _host_composed_attach_env

    held = _write_meta(tmp_path / "planner", {"name": "s", **TYPED})
    placement: Any = SimpleNamespace(mode="standalone", planner_artifacts_dir=str(held))
    env = _host_composed_attach_env("Go", project_name="proj", placement=placement)
    assert _handed_on(env, monkeypatch) == TYPED


# -- the launch value reaches the runner ----------------------------------------


def test_the_runner_reads_the_level_before_anything_else_can(home: Path) -> None:
    from sase.agent._runner_start_values import SETTLED_LAUNCH_VALUES

    assert SASE_URGENCY_ENV in SETTLED_LAUNCH_VALUES


def test_a_phase_with_a_level_is_admitted_by_it(home: Path) -> None:
    _assert_follows(worker(home, f"%u:2 {LINE}\nGo", timestamp=CODER))


def test_planners_keep_the_machines_limit(home: Path) -> None:
    state = urgency_state()
    assert state is not None
    meta = read_turn(planner(home, agent_role="planner", **TYPED))
    found = resolve_turn_queue_weight(
        predecessor=None,
        turn_role="planner",
        project="proj",
        urgency=turn_urgency(meta, state["table"]),
    )
    assert found.capacity_source != "urgency"
