"""Tests for the working time of one whole agent session."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.ace.tui.models.agent import Agent, AgentType, compute_row_runtime
from sase.agent.session_runtime import agent_session_runtime_seconds
from sase.axe.run_agent_runtime import format_agent_session_runtime
from sase.core.process_identity import process_identity_token
from sase.core.time import get_timezone
from tests._agent_names_fixtures import make_agent
from tests.test_agent_names_group_indexed_lookup import _current_owner, _rebuild_index

_BASE = datetime(2026, 7, 1, 12, 0, tzinfo=UTC)
_ROOT = "20260701120000"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _current_owner(monkeypatch)
    with patch.object(Path, "home", return_value=tmp_path):
        yield


def _at(minute: float) -> datetime:
    return _BASE + timedelta(minutes=minute)


def _suffix(index: int) -> str:
    return f"202607011200{index:02d}"


def _turn(
    tmp_path: Path,
    index: int,
    role: str,
    *,
    start: float | None = None,
    stop: float | None = None,
    finished: float | None = None,
    outcome: str = "completed",
    **meta: object,
) -> Path:
    extra: dict[str, object] = dict(meta)
    extra.setdefault("agent_session_role", role)
    if start is not None:
        extra["run_started_at"] = _at(start).isoformat()
    if stop is not None:
        extra["stopped_at"] = _at(stop).isoformat()
    artifacts = make_agent(
        tmp_path,
        "proj",
        _suffix(index),
        f"foo--{role}-{index}",
        workflow_name="foo",
        agent_session="foo",
        role_suffix=f"--{role}",
        parent_timestamp=_ROOT if index else None,
        extra_meta=extra,
    )
    if finished is not None:
        (artifacts / "done.json").write_text(
            json.dumps({"outcome": outcome, "finished_at": _at(finished).timestamp()})
        )
    return artifacts


def _total(finishing: Path, minute: float, *, start: float | None = None) -> float:
    _rebuild_index()
    seconds = agent_session_runtime_seconds(
        finishing,
        run_started_at=None if start is None else _at(start).isoformat(),
        completion_time=_at(minute),
    )
    assert seconds is not None
    return seconds / 60


def test_agent_and_monitor_turns_count_without_the_gaps(tmp_path: Path) -> None:
    _turn(tmp_path, 0, "plan", start=0, stop=2)
    _turn(tmp_path, 1, "monitor", start=10, stop=13)
    last = _turn(tmp_path, 2, "code", start=20)

    assert _total(last, 24) == 2 + 3 + 4


def test_gate_turn_is_left_out_but_an_agent_turn_that_led_to_one_counts(
    tmp_path: Path,
) -> None:
    gate_turn = {"kind": "gate", "id": "gate-1", "state": "settled"}
    _turn(
        tmp_path,
        0,
        "review",
        start=0,
        stop=2,
        agent_session_turn=gate_turn,
        gate_id="gate-1",
    )
    _turn(
        tmp_path,
        1,
        "gate",
        start=2,
        stop=90,
        agent_session_turn=gate_turn,
        gate_id="gate-1",
    )
    last = _turn(tmp_path, 2, "code", start=100)

    assert _total(last, 101) == 2 + 1


def test_overlapping_turns_are_counted_once(tmp_path: Path) -> None:
    _turn(tmp_path, 0, "plan", start=0, stop=5)
    last = _turn(tmp_path, 1, "review", start=3)

    assert _total(last, 8) == 8


@pytest.mark.parametrize("finished", [None, 2])
def test_finishing_turn_ends_at_completion_time(
    tmp_path: Path, finished: float | None
) -> None:
    last = _turn(tmp_path, 0, "code", start=0, finished=finished)

    assert _total(last, 5) == 5


def test_finishing_turn_without_a_recorded_start_uses_the_argument(
    tmp_path: Path,
) -> None:
    last = _turn(tmp_path, 0, "code")

    assert _total(last, 5, start=1) == 4


@pytest.mark.parametrize("alive", [True, False])
def test_turn_without_an_end_counts_only_while_its_runner_lives(
    tmp_path: Path, alive: bool
) -> None:
    if alive:
        pid = os.getpid()
        meta = {"pid": pid, "process_identity": process_identity_token(pid)}
    else:
        process = subprocess.Popen([sys.executable, "-c", ""])
        process.wait()
        meta = {"pid": process.pid}
    _turn(tmp_path, 0, "plan", start=0, **meta)
    last = _turn(tmp_path, 1, "review", start=30)

    assert _total(last, 40) == (40 if alive else 10)


def test_abandoned_finish_never_reopens_a_turn(tmp_path: Path) -> None:
    pid = os.getpid()
    _turn(
        tmp_path,
        0,
        "plan",
        start=0,
        finished=25,
        outcome="abandoned",
        pid=pid,
        process_identity=process_identity_token(pid),
    )
    last = _turn(tmp_path, 1, "code", start=30)

    assert _total(last, 40) == 10


def test_older_generation_of_the_same_name_is_left_out(tmp_path: Path) -> None:
    make_agent(
        tmp_path,
        "proj",
        "20260601120000",
        "foo--plan",
        workflow_name="foo",
        agent_session="foo",
        role_suffix="--plan",
        extra_meta={
            "run_started_at": _at(-100).isoformat(),
            "stopped_at": _at(-50).isoformat(),
        },
    )
    last = _turn(tmp_path, 0, "plan", start=0)

    assert _total(last, 3) == 3


def test_answered_asker_ends_at_its_question(tmp_path: Path) -> None:
    _turn(
        tmp_path,
        0,
        "ask",
        start=0,
        stop=50,
        questions_submitted_at=[_at(2).isoformat()],
        question_response_path="/tmp/question_response.json",
    )
    last = _turn(tmp_path, 1, "code", start=60)

    assert _total(last, 61) == 2 + 1


def test_stopped_planner_and_feedback_turns_end_at_their_submission(
    tmp_path: Path,
) -> None:
    _turn(
        tmp_path,
        0,
        "plan",
        start=0,
        stop=50,
        plan_submitted_at=[_at(2).isoformat()],
    )
    _turn(
        tmp_path,
        1,
        "feedback",
        start=60,
        stop=90,
        # The first submission is inherited from before this turn started.
        plan_submitted_at=[_at(2).isoformat(), _at(63).isoformat()],
        feedback_submitted_at=[_at(70).isoformat()],
    )
    last = _turn(tmp_path, 2, "code", start=100)

    assert _total(last, 101) == 2 + 3 + 1


def _row(suffix: str, **fields: object) -> Agent:
    return Agent(
        cl_name="foo",
        project_file="/tmp/proj.sase",
        raw_suffix=suffix,
        agent_session="foo",
        **fields,  # type: ignore[arg-type]
    )


def _session_row(planner: Agent, coder: Agent) -> Agent:
    root = _row(
        _ROOT,
        agent_type=AgentType.WORKFLOW,
        status="TALE DONE",
        start_time=planner.start_time,
        agent_session_role="root",
        plan_chain_root=True,
    )
    root.followup_agents.append(coder)
    root.runtime_children.extend([planner, coder])
    return root


@pytest.mark.parametrize(
    ("planner_start", "coder_finished"),
    [(0, None), (None, None), (0, 8.5)],
    ids=["approved-planner", "missing-run-start", "done-precedes-stop"],
)
def test_total_matches_the_agents_tab_session_row(
    tmp_path: Path, planner_start: float | None, coder_finished: float | None
) -> None:
    launch = datetime.strptime(_ROOT, "%Y%m%d%H%M%S").replace(tzinfo=get_timezone())
    # Anchor the session on the launch time, which a row without a run start uses.
    offset = (launch - _BASE).total_seconds() / 60
    submitted = _at(offset + 2)
    _turn(
        tmp_path,
        0,
        "plan",
        start=None if planner_start is None else offset + planner_start,
        stop=offset + 7,
        plan_submitted_at=[submitted.isoformat()],
        plan_approved=True,
        plan_action="tale",
    )
    coder = _turn(
        tmp_path,
        1,
        "code",
        start=offset + 8,
        stop=offset + 9,
        finished=None if coder_finished is None else offset + coder_finished,
    )
    middle = _turn(tmp_path, 2, "commit", start=offset + 9)
    completion = _at(offset + 9)

    planner_row = _row(
        _ROOT,
        agent_type=AgentType.WORKFLOW,
        status="TALE DONE",
        start_time=launch,
        run_start_time=(None if planner_start is None else _at(offset + planner_start)),
        stop_time=_at(offset + 7),
        plan_times=[submitted],
        role_suffix="--plan",
        parent_workflow="ace-run",
        parent_timestamp=_ROOT,
        step_type="agent",
    )
    coder_row = _row(
        _suffix(1),
        agent_type=AgentType.RUNNING,
        status="TALE DONE",
        start_time=_at(offset + 8),
        run_start_time=_at(offset + 8),
        stop_time=_at(offset + 9),
        role_suffix="--code",
        parent_timestamp=_ROOT,
    )
    assert coder.is_dir()
    _rebuild_index()

    shown = format_agent_session_runtime(
        artifacts_dir=middle,
        launch_timestamp_suffix=_suffix(2),
        run_started_at=None,
        completion_time=completion,
    )

    row = _session_row(planner_row, coder_row)
    assert shown == compute_row_runtime(row, now=completion)[1]
    if planner_start is not None:
        assert shown == "3m"
