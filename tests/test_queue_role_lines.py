"""``%queue(..., role=...)`` from the prompt to every later turn's admission."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.role_request import GRANTED, STAGED
from sase.axe.role_grant import end_role_grant
from sase.axe.run_agent_helpers import create_followup_artifacts
from sase.axe.run_agent_successor_admission import (
    admit_inprocess_successor,
    prompt_queue_roles,
    prompt_queue_weight,
)
from sase.axe.run_agent_wait_slots import _try_claim_runner_slot
from sase.macro.directives import extract_prompt_directives
from tests._queue_role_weight_helpers import (
    attach_plan,
    boot_turn,
    direct_phase_request,
    machine,
    occupied,
    own_process_fields,
    planner,
    read_turn,
    write_turn,
    PHASE,
)
from tests._role_request_helpers import (
    ask,
    next_turn,
    other_agent,
    staged_payload,
    weight_and_role,
    worker_machine,
)

ROOT = "20261229120000"
OTHER = "20261229120100"
CODER = "20261229120200"
LATER = "20261229120300"
LINE = "%q(0.5x, p=20, w=2, role=worker)"
SAVED = {
    "worker": {"queue_capacity_multiplier": 0.5, "priority": 20, "weight": 2.0},
}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(path))
    return path


def _claim(path: Path, prompt: str = "", implied: int | None = None) -> bool:
    """Ask once for a turn's slot with what its own prompt says."""
    meta = read_turn(path)
    _, own = extract_prompt_directives(prompt)
    started, _parked = _try_claim_runner_slot(
        artifacts_dir=str(path),
        cl_name="cl",
        timestamp=path.name,
        directive_threshold=own.queue_capacity,
        directive_queue_capacity_multiplier=own.queue_capacity_multiplier,
        directive_priority=own.wait_priority,
        directive_priority_implied=implied,
        directive_queue_weight=meta["queue_weight"],
        directive_queue_weight_explicit=meta["queue_weight_explicit"],
        agent_meta=meta,
        claim=lambda: "started",
    )
    return started is not None


def _parked(path: Path | str) -> dict[str, Any]:
    """Return what a queued turn asks for, as the other waiters see it."""
    marker = json.loads((Path(path) / "waiting.json").read_text("utf-8"))
    if marker.get("queue_capacity_explicit") is False:
        # How a marker says that the turn has no limit of its own.
        assert marker.pop("queue_capacity") == 0
    keys = (
        "queue_capacity",
        "queue_capacity_multiplier",
        "queue_capacity_from_role",
        "wait_priority",
        "wait_priority_explicit",
        "queue_weight",
    )
    return {key: marker[key] for key in keys if key in marker}


FOLLOWS_THE_LINE = {
    "queue_capacity_multiplier": 0.5,
    "wait_priority": 20,
    "wait_priority_explicit": True,
    "queue_weight": 2.0,
}


def _planner(home: Path, prompt: str = LINE, **meta: Any) -> Path:
    """Write a running planner that was launched with *prompt*."""
    _, directives = extract_prompt_directives(prompt)
    return planner(
        home,
        ROOT,
        agent_role="planner",
        queue_roles=dict(directives.queue_roles),
        **{**own_process_fields(), **meta},
    )


def _followup(
    turn: Path | str,
    *,
    suffix: str,
    prompt: str = "Go on",
    base: Mapping[str, Any] | None = None,
) -> Path:
    """Create the next turn of the loop, as an in-process successor does."""
    turn = Path(turn)
    return Path(
        create_followup_artifacts(
            "proj",
            dict(read_turn(turn) if base is None else base),
            suffix,
            turn.name,
            agent_name_override=f"s{suffix}",
            workflow_name="s",
            prev_artifacts_dir=str(turn),
            prompt_queue_weight=prompt_queue_weight(prompt),
            prompt_queue_roles=prompt_queue_roles(prompt, "proj"),
        )
    )


# -- what the launch records ---------------------------------------------------


def test_a_launch_keeps_the_line_apart_from_its_own_fields(home: Path) -> None:
    with worker_machine(8):
        path = boot_turn(home, ROOT, prompt=f"%role:planner %q:10 {LINE}\nPlan")
    meta = read_turn(path)
    assert meta["queue_roles"] == SAVED
    assert meta["queue_capacity"] == 10
    assert "wait_priority" not in meta
    assert weight_and_role(path) == (1.0, True, "planner")


def test_a_launch_without_a_line_records_nothing(home: Path) -> None:
    with worker_machine(8):
        path = boot_turn(home, ROOT, prompt="%q:10 Plan")
        later = _followup(path, suffix="--1")
    assert "queue_roles" not in read_turn(path)
    assert "queue_roles" not in read_turn(later)


def test_a_launch_that_has_the_role_uses_the_line_at_once(home: Path) -> None:
    other_agent(home, 4.0)
    with worker_machine(8):
        phase = boot_turn(
            home,
            CODER,
            prompt=f"{LINE}\nImplement",
            epic_work=PHASE,
            commit_request=direct_phase_request(),
        )
        assert weight_and_role(phase) == (2.0, True, "worker")
        assert not _claim(phase)
    assert _parked(phase) == FOLLOWS_THE_LINE


def test_a_re_exec_keeps_the_line_and_the_settled_weight(home: Path) -> None:
    with worker_machine(8):
        root = _planner(home)
        plan = attach_plan(root, role="code")
        first = read_turn(boot_turn(home, CODER, plan=plan, prompt="Implement"))
        again = read_turn(boot_turn(home, CODER, plan=plan, prompt="Implement"))
    assert first["queue_roles"] == again["queue_roles"] == SAVED
    assert first["queue_weight"] == again["queue_weight"] == 2.0


# -- a planner that borrows the role -------------------------------------------


def test_a_request_granted_at_once_ignores_the_line(home: Path) -> None:
    root = _planner(home)
    with worker_machine(4):
        # The line's own limit here is 2 units, less than the 4 it is given.
        assert ask(root).outcome == GRANTED
    assert weight_and_role(root) == (4.0, True, "worker")
    assert occupied() == {ROOT: 4.0}


@pytest.mark.parametrize("borrowed", ["at_once", "queued", None])
def test_the_coder_after_a_request_follows_the_line(
    home: Path, borrowed: str | None
) -> None:
    root = _planner(home)
    last = root
    if borrowed == "at_once":
        with worker_machine(8):
            assert ask(root).outcome == GRANTED
    elif borrowed == "queued":
        blocker = other_agent(home, 4.0)
        with worker_machine(5):
            assert ask(root).outcome == STAGED
            last = Path(next_turn(root, staged_payload(root)))
            assert weight_and_role(last) == (4.0, True, "worker")
            assert not _claim(last)
        # It waits for the whole machine at the normal priority.
        assert _parked(last) == {
            "wait_priority": 10,
            "wait_priority_explicit": False,
            "queue_weight": 4.0,
        }
        (blocker / "done.json").write_text("{}", encoding="utf-8")
        ctx, state = _loop(root, last)
        with worker_machine(4):
            admit_inprocess_successor(ctx, state)
        assert occupied() == {last.name: 4.0}
    end_role_grant(str(last))
    assert weight_and_role(last)[::2] == (1.0, "planner")

    with worker_machine(8):
        coder = _followup(last, suffix="--code")
        assert weight_and_role(coder) == (2.0, True, "worker")
        assert "run_started_at" not in read_turn(coder)
        other_agent(home, 4.0, LATER)
        assert not _claim(coder)
        assert _parked(coder) == FOLLOWS_THE_LINE


def _loop(root: Path, turn: Path, prompt: str = "Go on") -> tuple[Any, Any]:
    ctx = SimpleNamespace(
        artifacts_dir=str(root), cl_name="cl", agent_meta=read_turn(root)
    )
    return ctx, SimpleNamespace(current_artifacts_dir=str(turn), current_prompt=prompt)


# -- later turns ---------------------------------------------------------------


def _member(turn: Path, kind: str) -> Path:
    from sase.turns.member import create_agent_session_turn_member

    return Path(
        create_agent_session_turn_member(
            "proj",
            read_turn(turn),
            agent_session="s",
            suffix=f"--{kind}",
            prev_artifacts_timestamp=turn.name,
            workspace_num=None,
            turn_kind=kind,
            agent_session_role=kind,
            prev_artifacts_dir=str(turn),
        )
    )


@pytest.mark.parametrize("between", ["question", "monitor", "gate"])
def test_the_line_survives_the_turn_between(home: Path, between: str) -> None:
    root = _planner(home)
    with worker_machine(8):
        turn = (
            _followup(root, suffix="--1")
            if between == "question"
            else _member(root, between)
        )
        assert read_turn(turn)["queue_roles"] == SAVED
        assert weight_and_role(turn)[::2] == (1.0, "planner")
        same_process = _followup(turn, suffix="--code")
        own_process = boot_turn(home, LATER, plan=attach_plan(root, turn, role="code"))
    for coder in (same_process, own_process):
        assert read_turn(coder)["queue_roles"] == SAVED
        assert weight_and_role(coder) == (2.0, True, "worker")


def test_the_loops_stale_launch_record_does_not_hide_the_line(home: Path) -> None:
    root = _planner(home)
    with worker_machine(8):
        coder = _followup(
            root, suffix="--code", base={"name": "s--plan", "agent_session": "s"}
        )
    assert read_turn(coder)["queue_roles"] == SAVED


def test_a_person_who_joins_the_session_gets_its_line(home: Path) -> None:
    root = _planner(home)
    plan = attach_plan(root, role="1", host_composed=False)
    with worker_machine(8):
        path = boot_turn(
            home,
            LATER,
            plan=plan,
            prompt="%q(6, role=worker) %q(p=3, role=planner)\nGo",
        )
    assert read_turn(path)["queue_roles"] == {
        "worker": {"queue_capacity": 6, "priority": 20, "weight": 2.0},
        "planner": {"priority": 3},
    }


def test_a_later_line_wins_value_by_value(home: Path) -> None:
    root = _planner(home)
    with worker_machine(8):
        coder = _followup(root, suffix="--code", prompt="%q(1.5x, role=worker)\nGo")
    assert read_turn(coder)["queue_roles"] == {
        "worker": {**SAVED["worker"], "queue_capacity_multiplier": 1.5}
    }


def test_a_same_role_turn_keeps_the_weight_before_it(home: Path) -> None:
    root = _planner(home)
    with worker_machine(8):
        coder = _followup(root, suffix="--code", prompt="%q(w=3)\nImplement")
        later = _followup(coder, suffix="--1")
    assert weight_and_role(coder) == (3.0, True, "worker")
    assert weight_and_role(later) == (3.0, True, "worker")
    assert read_turn(later)["run_started_at"]


def test_the_monitor_follow_up_prompt_repeats_the_line(home: Path) -> None:
    from sase.monitor.continuation_delivery import queue_launch_prefix

    meta = {
        "queue_weight": 1.0,
        "queue_weight_explicit": False,
        "queue_roles": {**SAVED, "gone": {"priority": 1}},
    }
    with worker_machine(8):
        prefix = queue_launch_prefix(meta, "proj")
        both = queue_launch_prefix({**meta, "wait_priority": 5}, "proj")
    line = "%queue(capacity=0.5x, priority=20, weight=2, role=worker)\n"
    # A launch would refuse the role that the project no longer defines.
    assert prefix == line
    assert both == f"%queue(priority=5)\n{line}"
    assert extract_prompt_directives(f"{both}Go")[1].queue_roles == SAVED


# -- the lookup order, one value at a time -------------------------------------

CONFIGURED = {"worker": {"weight": 4, "capacity": 7}}


@pytest.mark.parametrize(
    ("line", "own", "edit", "expected"),
    [
        # The default.
        (None, "", {}, (None, None, 10)),
        ("%q(w=4, role=worker)", "", {}, (7, True, 10)),
        ("%q(6, role=worker)", "", {}, (6, None, 10)),
        ("%q(p=20, role=worker)", "", {}, (7, True, 20)),
        ("%q(6, p=20, role=worker)", "%q:5", {}, (5, None, 20)),
        ("%q(6, p=20, role=worker)", "%q(p=3)", {}, (6, None, 3)),
        (
            "%q(6, p=20, role=worker)",
            "%q(5, p=3)",
            {"queue_capacity": 4, "queue_capacity_explicit": True},
            (4, None, 3),
        ),
        (
            "%q(6, p=20, role=worker)",
            "",
            {"wait_priority": 1, "wait_priority_explicit": True},
            (6, None, 1),
        ),
    ],
)
def test_each_value_takes_the_first_source_that_sets_it(
    home: Path,
    line: str | None,
    own: str,
    edit: dict[str, Any],
    expected: tuple[int | None, bool | None, int],
) -> None:
    other_agent(home, 20.0)
    settings = CONFIGURED if line else {"worker": {"weight": 4}}
    with (
        worker_machine(20),
        patch(
            "sase.core.runner_slots._queue_weight._role_config", return_value=settings
        ),
    ):
        root = _planner(home, line or "Plan")
        coder = boot_turn(home, CODER, plan=attach_plan(root, role="code"), prompt=own)
        assert not _claim(coder, own)
        if edit:
            marker = coder / "waiting.json"
            marker.write_text(json.dumps({**json.loads(marker.read_text()), **edit}))
            assert not _claim(coder, own)
        parked = _parked(coder)
        # A second poll reads back its own marker and must not drift.
        assert not _claim(coder, own)
        assert _parked(coder) == parked
    assert (
        parked.get("queue_capacity"),
        parked.get("queue_capacity_from_role"),
        parked["wait_priority"],
    ) == expected


@pytest.mark.parametrize(
    ("line", "own", "weight"),
    [
        ("%q(6, role=worker)", "", 4.0),
        ("%q(w=2, role=worker)", "", 2.0),
        ("%q(w=0, role=worker)", "", 0.0),
        ("%q(w=2, role=worker)", "%q(w=3)", 3.0),
        ("%q(w=2, role=default)", "", 4.0),
    ],
)
def test_the_weight_takes_the_first_source_that_sets_it(
    home: Path, line: str, own: str, weight: float
) -> None:
    root = _planner(home, line)
    with worker_machine(8):
        coder = _followup(root, suffix="--code", prompt=f"{own}\nImplement")
        other = boot_turn(home, LATER, plan=attach_plan(root, role="code"), prompt=own)
    assert weight_and_role(coder) == (weight, True, "worker")
    assert weight_and_role(other) == (weight, True, "worker")


def test_a_line_for_default_limits_a_plain_launch_only(home: Path) -> None:
    other_agent(home, 6.0)
    line = "%q(3, p=20, role=default)"
    with worker_machine(8):
        plain = boot_turn(home, ROOT, prompt=f"{line}\nFix the typo")
        coder = _followup(plain, suffix="--code")
        assert not _claim(plain)
        assert not _claim(coder)
    assert (_parked(plain)["queue_capacity"], _parked(plain)["wait_priority"]) == (
        3,
        20,
    )
    assert "queue_capacity" not in _parked(coder)
    assert _parked(coder)["wait_priority"] == 10


def test_a_typed_share_passes_the_machine_limit_and_a_configured_one_does_not(
    home: Path,
) -> None:
    other_agent(home, 8.0)
    for timestamp, line, starts in (
        (CODER, "%q(1.5x, role=worker)", True),
        (LATER, "%q(p=10, role=worker)", False),
    ):
        root = _planner(home, line)
        with (
            worker_machine(8),
            patch(
                "sase.core.runner_slots._queue_weight._role_config",
                return_value={"worker": {"weight": 2, "capacity": "1.5x"}},
            ),
        ):
            coder = boot_turn(home, timestamp, plan=attach_plan(root, role="code"))
            (root / "done.json").write_text("{}", encoding="utf-8")
            assert _claim(coder) is starts


def test_the_line_beats_the_priority_of_an_agent_that_holds_others(home: Path) -> None:
    other_agent(home, 8.0)
    root = _planner(home)
    with worker_machine(8):
        coder = boot_turn(home, CODER, plan=attach_plan(root, role="code"))
        assert not _claim(coder, implied=0)
    assert _parked(coder)["wait_priority"] == 20


def test_an_in_process_coder_waits_for_the_line(home: Path) -> None:
    from sase.axe.run_agent_wait_slots import try_claim_runner_slot_without_parking

    root = _planner(home, "%q(6, role=worker)")
    blocker = other_agent(home, 4.0)
    outcomes: list[str | None] = []

    def wait(*args: Any, **kwargs: Any) -> str:
        outcomes.append(try_claim_runner_slot_without_parking(*args, **kwargs))
        (blocker / "done.json").write_text("{}", encoding="utf-8")
        outcomes.append(try_claim_runner_slot_without_parking(*args, **kwargs))
        assert outcomes[-1] is not None
        return outcomes[-1]

    with worker_machine(20):
        coder = _followup(root, suffix="--code")
        ctx, state = _loop(root, coder)
        with patch("sase.axe.run_agent_successor_admission.wait_for_runner_slot", wait):
            admit_inprocess_successor(ctx, state)
    # Twenty units are on the machine, and the coder still waited for its six.
    assert outcomes[0] is None
    assert occupied() == {coder.name: 4.0}


def test_damaged_saved_lines_never_stop_a_turn(home: Path) -> None:
    write_turn(
        home,
        ROOT,
        {
            "name": "s--plan",
            "agent_session": "s",
            "queue_weight": 1.0,
            "pid": os.getpid(),
            "queue_roles": {"worker": {"weight": -1, "priority": 20}, "B AD": 3},
        },
    )
    root = home / "projects" / "proj" / "artifacts" / "ace-run" / ROOT
    with worker_machine(8):
        coder = _followup(root, suffix="--code")
    assert read_turn(coder)["queue_roles"] == {"worker": {"priority": 20}}
    assert weight_and_role(coder) == (4.0, True, "worker")
