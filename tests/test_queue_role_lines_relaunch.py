"""Role lines through restarts, retries, edited relaunches and hijacks."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.agent.hijack.recover_target import conflicting_launch_directives
from sase.axe.queue_weight_stamp import (
    SASE_QUEUE_ROLES_ENV,
    SASE_ROLE_GRANT_ENV,
    consume_queue_roles_env,
    relaunch_queue_weight_role_env,
)
from sase.core.runner_slots.role_grant import GRANT_QUEUED, new_role_grant
from tests._queue_role_weight_helpers import attach_plan, boot_turn, read_turn
from tests._role_request_helpers import weight_and_role, worker_machine
from tests.test_launch_bead import _restarted_env, _write_meta

ROOT = "20261229120000"
CODER = "20261229120200"
SAVED = {
    "worker": {"queue_capacity_multiplier": 0.5, "priority": 20, "weight": 2.0},
}
CODER_META = {"name": "s--code", "agent_role": "worker", "queue_roles": SAVED}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(path))
    monkeypatch.delenv(SASE_QUEUE_ROLES_ENV, raising=False)
    return path


def _consume(env: dict[str, str] | None, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv(SASE_QUEUE_ROLES_ENV, (env or {})[SASE_QUEUE_ROLES_ENV])
    roles = consume_queue_roles_env()
    # The next launch of this agent does not see it.
    assert consume_queue_roles_env() == {}
    return roles


@pytest.mark.parametrize("how", ["restart", "retry", "hijack"])
def test_a_new_attempt_at_a_coder_gets_the_sessions_line(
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
    told = _consume(env, monkeypatch)
    assert told == SAVED
    with worker_machine(8):
        coder = boot_turn(home, CODER, role="worker", queue_roles=told)
        again = boot_turn(home, CODER, role="worker")
    assert read_turn(coder)["queue_roles"] == read_turn(again)["queue_roles"] == SAVED
    assert weight_and_role(coder) == (2.0, True, "worker")


def test_the_prompts_own_line_wins_over_the_one_handed_on(home: Path) -> None:
    with worker_machine(8):
        root = boot_turn(
            home,
            ROOT,
            prompt="%role:planner %q(6, role=worker)\nPlan",
            queue_roles=SAVED,
        )
    assert read_turn(root)["queue_roles"] == {
        "worker": {"queue_capacity": 6, "priority": 20, "weight": 2.0}
    }


def test_a_retried_session_member_keeps_a_line_that_its_planner_lacks(
    home: Path,
) -> None:
    with worker_machine(8):
        root = boot_turn(home, ROOT, prompt="%role:planner %q(6, role=worker)\nPlan")
        coder = boot_turn(
            home,
            CODER,
            plan=attach_plan(root, role="code"),
            queue_roles={"worker": {"weight": 3.0}},
        )
    assert read_turn(coder)["queue_roles"] == {
        "worker": {"queue_capacity": 6, "weight": 3.0}
    }


def test_a_new_attempt_at_a_borrowed_turn_keeps_the_line_for_later_ones() -> None:
    planner = {"agent_role": "planner", "queue_weight": 1.0, "queue_roles": SAVED}
    grant = new_role_grant(
        planner,
        role="worker",
        weight=4.0,
        reason="Run the tests",
        how=GRANT_QUEUED,
        requested_at="2026-12-29T12:00:00Z",
    )
    env = relaunch_queue_weight_role_env({**planner, "role_grant": grant})
    assert env.keys() == {SASE_ROLE_GRANT_ENV, SASE_QUEUE_ROLES_ENV}


def test_a_coder_outside_the_planners_session_gets_its_line(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.main.plan_direct_approval_launch import _host_composed_attach_env

    planner = _write_meta(tmp_path / "planner", {"name": "s", "queue_roles": SAVED})
    placement: Any = SimpleNamespace(
        mode="standalone", planner_artifacts_dir=str(planner)
    )
    env = _host_composed_attach_env("Go", project_name="proj", placement=placement)
    assert _consume(env, monkeypatch) == SAVED


@pytest.mark.parametrize(
    ("prompt", "handed_on"),
    [
        # A later turn's prompt has no line of its own.
        ("Implement", SAVED),
        ("%q:3 %q(6, role=planner)\nImplement", SAVED),
        # What the replayed prompt said is there to change or remove.
        (
            "%q(6, role=worker)\nImplement",
            {"worker": {"priority": 20, "weight": 2.0}},
        ),
        ("%q(0.5x, p=20, w=2, role=worker)\nPlan", None),
    ],
)
def test_an_edited_prompt_decides_about_its_own_lines(
    monkeypatch: pytest.MonkeyPatch, prompt: str, handed_on: Any
) -> None:
    env = relaunch_queue_weight_role_env(CODER_META, replayed_prompt=prompt)
    if handed_on is None:
        assert SASE_QUEUE_ROLES_ENV not in env
    else:
        assert _consume(env, monkeypatch) == handed_on


@pytest.mark.parametrize("raw", ["", "{", "[]", '{"worker": 3}'])
def test_a_damaged_launch_value_reads_as_no_line(
    monkeypatch: pytest.MonkeyPatch, raw: str
) -> None:
    monkeypatch.setenv(SASE_QUEUE_ROLES_ENV, raw)
    assert consume_queue_roles_env() == {}


def test_the_prompt_that_continues_a_hijacked_agent_refuses_a_line() -> None:
    assert conflicting_launch_directives("%q(20, role=worker)\nGo on") == [
        "%queue role line"
    ]
    assert conflicting_launch_directives("%q:3\nGo on") == ["%queue budget"]
    assert conflicting_launch_directives("Go on") == []
