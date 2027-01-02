"""A turn that SASE stopped reads the same through every loader.

The fixtures are marker files as the runner leaves them: the done marker
records the stop, while the killed workflow and its step still say ``failed``
or ``running``.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models._loaders._done_loaders import _load_done_agent_for_dir
from sase.ace.tui.models._projected_record import hydrate_projected_agent
from sase.ace.tui.models._projected_record_load import load_projected_selection_detail
from sase.ace.tui.models._session_turn_detail import (
    retain_turn_details,
    shown_stop_reason,
    turn_detail_requests,
    turn_detail_signature,
)
from sase.ace.tui.models.agent import Agent
from sase.agent.status_buckets import agent_status_bucket
from tests._stopped_turn_helpers import (
    CANCELED_DONE,
    KILL_ERROR,
    KILL_TRACEBACK,
    LOADERS,
    REASON,
    ROOT,
    SECOND,
    THIRD,
    canceled_turn_done,
    main_step,
    turn_row,
    write_turn,
)
from tests.ace.tui.models.test_monitor_roster_capacity import projects as projects

_COMPLETED = {"outcome": "completed"}
_PLAN_ROOT = {"plan_chain_root": True, "role_suffix": "--plan", "plan": True}

every_loader = pytest.mark.parametrize("loader", sorted(LOADERS))


def _assert_stopped(row: Agent, status: str = "CANCELED") -> None:
    assert (row.status, agent_status_bucket(row)) == (status, "Done")
    assert row.error_message is None
    assert row.error_traceback is None
    assert not row.runner_is_live


def _turn_meta(kind: str, **overrides: Any) -> dict[str, Any]:
    return {
        f"{kind}_id": f"{kind}-1",
        f"{kind}_state": "stopped",
        f"{kind}_start_status": "WAITING",
        f"{kind}_stop_status": "SETTLED",
        "role_suffix": f"--{kind}",
        **overrides,
    }


@every_loader
@pytest.mark.parametrize(
    ("workflow", "step"),
    [("failed", "failed"), ("running", "running"), ("failed", "running")],
)
def test_canceled_agent_beats_its_killed_workflow(
    projects: Path, loader: str, workflow: str, step: str
) -> None:
    write_turn(
        projects, ROOT, name="demo", done=CANCELED_DONE, workflow=workflow, step=step
    )
    agents = LOADERS[loader](projects)
    for row in (turn_row(agents, ROOT), main_step(agents, ROOT)):
        _assert_stopped(row)

    # Selecting the row, then its step, reads the full record again. Neither may
    # get the kill's traceback back.
    for row in (turn_row(agents, ROOT), main_step(agents, ROOT)):
        if row.record_shape != "full":
            assert hydrate_projected_agent(row)
        _assert_stopped(row)
        assert row.stop_reason == REASON


def test_filesystem_loader_reads_the_stop(projects: Path) -> None:
    directory = write_turn(
        projects, ROOT, name="demo", done=CANCELED_DONE, workflow="failed"
    )
    row = _load_done_agent_for_dir(directory, "ace-run", {}, {})
    assert row is not None
    _assert_stopped(row)
    assert row.stop_reason == REASON


@every_loader
def test_forced_kill_with_an_error_in_the_done_marker(
    projects: Path, loader: str
) -> None:
    done = CANCELED_DONE | {"error": KILL_ERROR, "traceback": KILL_TRACEBACK}
    write_turn(projects, ROOT, name="demo", done=done)
    _assert_stopped(turn_row(LOADERS[loader](projects), ROOT))


@every_loader
def test_canceled_before_it_started(projects: Path, loader: str) -> None:
    write_turn(projects, ROOT, name="demo", done=CANCELED_DONE)
    (projects / "demo/artifacts/ace-run" / ROOT / "waiting.json").write_text("{}")
    _assert_stopped(turn_row(LOADERS[loader](projects), ROOT))


@every_loader
@pytest.mark.parametrize(
    ("done", "status"),
    [
        ({"outcome": "stopped"}, "STOPPED"),
        ({"outcome": "stopped", "status_label": "  "}, "STOPPED"),
        ({"outcome": "completed", "repeat_stopped": True}, "STOPPED"),
        (
            {
                "outcome": "completed",
                "repeat_stopped": True,
                "status_label": "CANCELED",
            },
            "STOPPED",
        ),
    ],
)
def test_older_stops_and_skipped_slots_stay_stopped(
    projects: Path, loader: str, done: dict[str, Any], status: str
) -> None:
    write_turn(projects, ROOT, name="demo", done=done, workflow="failed")
    _assert_stopped(turn_row(LOADERS[loader](projects), ROOT), status)


@every_loader
def test_a_kill_without_a_stop_request_stays_failed(
    projects: Path, loader: str
) -> None:
    done = {"outcome": "failed", "error": KILL_ERROR, "traceback": KILL_TRACEBACK}
    write_turn(projects, ROOT, name="demo", done=done, workflow="failed", step="failed")
    agents = LOADERS[loader](projects)
    for row in (turn_row(agents, ROOT), main_step(agents, ROOT)):
        assert (row.status, agent_status_bucket(row)) == ("FAILED", "Failed")
        assert row.error_message == KILL_ERROR
        assert row.stop_reason is None


@every_loader
def test_finished_step_and_other_project_stay_intact(
    projects: Path, loader: str
) -> None:
    write_turn(
        projects, ROOT, name="demo", done=CANCELED_DONE, workflow="failed", step="done"
    )
    (projects / "demo/artifacts/ace-run" / ROOT / "prompt_step_main.json").write_text(
        '{"workflow_name": "ace-run", "step_name": "main", "step_type": "agent",'
        ' "step_index": 0, "total_steps": 1, "status": "completed"}'
    )
    failed = {"outcome": "failed", "error": KILL_ERROR}
    write_turn(
        projects,
        ROOT,
        name="other",
        done=failed,
        workflow="failed",
        step="failed",
        project="other",
    )
    agents = LOADERS[loader](projects)
    _assert_stopped(turn_row(agents, ROOT))
    assert main_step(agents, ROOT).status == "DONE"
    for row in (turn_row(agents, ROOT, "other"), main_step(agents, ROOT, "other")):
        assert row.status == "FAILED"
        assert row.error_message == KILL_ERROR


@every_loader
@pytest.mark.parametrize("kind", ["monitor", "gate"])
def test_canceled_monitor_or_gate_shows_on_turn_and_session(
    projects: Path, loader: str, kind: str
) -> None:
    root_meta = _PLAN_ROOT if kind == "gate" else {"role_suffix": "--0"}
    write_turn(
        projects, ROOT, name="demo", session="demo", done=_COMPLETED, meta=root_meta
    )
    write_turn(
        projects,
        SECOND,
        name=f"demo--{kind}",
        session="demo",
        role=kind,
        parent=ROOT,
        done=canceled_turn_done(kind),
        meta=_turn_meta(kind),
        workflow="running",
    )
    agents = LOADERS[loader](projects)
    for timestamp in (SECOND, ROOT):
        row = turn_row(agents, timestamp)
        assert (row.status, agent_status_bucket(row)) == ("CANCELED", "Done")


@every_loader
def test_a_monitor_label_alone_is_not_a_cancellation(
    projects: Path, loader: str
) -> None:
    write_turn(projects, ROOT, name="demo", session="demo", done=_COMPLETED)
    write_turn(
        projects,
        SECOND,
        name="demo--monitor",
        session="demo",
        role="monitor",
        parent=ROOT,
        done=canceled_turn_done("monitor", monitor_state="completed"),
        meta=_turn_meta("monitor", monitor_state="completed"),
    )
    row = turn_row(LOADERS[loader](projects), SECOND)
    assert row.stop_settled_status is None


def _write_plain_session(projects: Path, *, third: dict[str, Any] | None) -> None:
    write_turn(
        projects,
        ROOT,
        name="demo",
        session="demo",
        done=_COMPLETED,
        meta={"role_suffix": "--0"},
    )
    write_turn(
        projects,
        SECOND,
        name="demo--1",
        session="demo",
        role="attempt",
        parent=ROOT,
        done=CANCELED_DONE,
        workflow="failed",
        step="failed",
    )
    if third is not None:
        write_turn(
            projects,
            THIRD,
            name="demo--2",
            session="demo",
            role="attempt",
            parent=ROOT,
            done=third,
        )


@every_loader
def test_canceled_follow_up_leads_a_plain_session(projects: Path, loader: str) -> None:
    _write_plain_session(projects, third=None)
    agents = LOADERS[loader](projects)
    root = turn_row(agents, ROOT)
    _assert_stopped(turn_row(agents, SECOND))
    _assert_stopped(root)

    if loader == "full":
        assert shown_stop_reason(root) == REASON
        return
    # The compact list leaves the reason out, so selecting the session loads it.
    assert shown_stop_reason(root) is None
    before = turn_detail_signature(root)
    requests = turn_detail_requests(root)
    loaded = load_projected_selection_detail(None, requests)
    assert retain_turn_details(root, loaded.turn_details)
    assert shown_stop_reason(root) == REASON
    assert turn_detail_signature(root) != before
    assert turn_detail_requests(root) == ()


@every_loader
def test_canceled_coder_after_an_approved_plan(projects: Path, loader: str) -> None:
    write_turn(
        projects,
        ROOT,
        name="demo",
        session="demo",
        done=_COMPLETED,
        meta=_PLAN_ROOT | {"plan_approved": True, "plan_action": "tale"},
    )
    write_turn(
        projects,
        SECOND,
        name="demo--code",
        session="demo",
        role="code",
        parent=ROOT,
        done=CANCELED_DONE,
        meta={"role_suffix": "--code"},
        workflow="failed",
    )
    agents = LOADERS[loader](projects)
    _assert_stopped(turn_row(agents, SECOND))
    _assert_stopped(turn_row(agents, ROOT))


@every_loader
def test_a_later_failure_replaces_the_cancellation(projects: Path, loader: str) -> None:
    _write_plain_session(projects, third={"outcome": "failed", "error": "boom"})
    agents = LOADERS[loader](projects)
    root = turn_row(agents, ROOT)
    assert (root.status, agent_status_bucket(root)) == ("FAILED", "Failed")
    assert root.stop_reason is None
    assert shown_stop_reason(root) is None
    _assert_stopped(turn_row(agents, SECOND))


@every_loader
@pytest.mark.parametrize(
    ("third", "status"),
    [({"outcome": "failed", "error": "boom"}, "FAILED"), (_COMPLETED, "DONE")],
)
def test_a_later_turn_updates_cached_rows(
    projects: Path, loader: str, third: dict[str, Any], status: str
) -> None:
    _write_plain_session(projects, third=third)
    agents = LOADERS[loader](projects)
    later = turn_row(agents, THIRD)
    cached = [row for row in agents if row is not later]
    root = turn_row(agents, ROOT)
    root.status, root.status_bucket = "DONE", None
    root.followup_agents = []
    apply_status_overrides(cached)
    assert root.status == "CANCELED"

    # The next refresh runs the rules again over rows that already mirrored.
    apply_status_overrides([*cached, later])
    assert root.status == status
    assert root.stop_reason is None
    apply_status_overrides([*cached, later])
    assert root.status == status


@every_loader
def test_canceled_epic_with_finished_phases(projects: Path, loader: str) -> None:
    clan = {"agent_clan": "sase-1", "agent_clan_generation": "g1"}
    write_turn(projects, ROOT, name="sase-1.1", done=_COMPLETED, meta=clan)
    write_turn(projects, SECOND, name="sase-1.2", done=CANCELED_DONE, meta=clan)
    [container] = [
        row
        for row in project_clan_tree(LOADERS[loader](projects))
        if row.is_clan_container
    ]
    assert (container.status, agent_status_bucket(container)) == ("CANCELED", "Done")


@every_loader
def test_dead_pid_leaves_a_canceled_row(projects: Path, loader: str) -> None:
    write_turn(
        projects,
        ROOT,
        name="demo",
        done=CANCELED_DONE,
        meta={"pid": 99999},
        workflow="running",
    )
    row = turn_row(LOADERS[loader](projects), ROOT)
    _assert_stopped(replace(row))
