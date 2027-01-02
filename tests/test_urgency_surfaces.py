"""Every screen and count reads the limit that a waiter's level gives now."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.ace.tui.models._loaders._compact_meta_enrichment import (
    enrich_agent_from_compact_meta,
)
from sase.ace.tui.models._loaders._meta_enrichment import (
    enrich_agent_from_meta,
    enrich_agent_from_meta_wire,
)
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_runner_slots import refresh_runner_slot_context
from sase.config.runner_limit_override import EffectiveRunnerLimitSnapshot
from sase.core.agent_scan_facade import scan_agent_artifacts, scan_agent_artifacts_list
from sase.core.runner_slots import (
    capacity_view,
    collect_runner_slot_records,
    machine_capacity_report_from_records,
)
from sase.core.runner_slots.role_grant import GRANTED_AT_ONCE, read_role_grant
from tests._queue_role_weight_helpers import machine, read_turn
from tests._urgency_helpers import LIMIT, Runner, UrgentMachine, busy, worker
from tests.ace.tui.widgets._agent_display_helpers import make_agent


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    return tmp_path / ".sase"


@pytest.fixture(autouse=True)
def urgent(home: Path, monkeypatch: pytest.MonkeyPatch) -> UrgentMachine:
    return UrgentMachine(monkeypatch)


@pytest.fixture
def waiter(home: Path, urgent: UrgentMachine) -> Iterator[Path]:
    """Yield a U3 worker that last checked at noon. It is 6 PM now."""
    busy(home, 48)
    turn = Runner(worker(home))
    with machine(LIMIT):
        assert not turn.poll()
    assert turn.marker()["queue_capacity"] == 24
    urgent.set_time("18:00")
    yield turn.path


def _rows(home: Path, path: Path) -> list[Agent]:
    """Return one row from each loader for the waiter."""
    projects = home / "projects"
    (full,) = (
        record
        for record in scan_agent_artifacts(projects).records
        if record.artifact_dir == str(path)
    )
    (compact,) = (
        record
        for record in scan_agent_artifacts_list(projects).records
        if record.artifact_dir == str(path)
    )
    rows = [
        make_agent(
            status="STARTING",
            artifacts_dir=str(path),
            raw_suffix=path.name,
            pid=os.getpid(),
        )
        for _ in range(3)
    ]
    enrich_agent_from_meta(rows[0], str(path))
    enrich_agent_from_meta_wire(rows[1], full.agent_meta, full.waiting, None)
    enrich_agent_from_compact_meta(rows[2], compact.meta, compact.waiting, None)
    return rows


def test_every_loaded_row_is_looked_up_again(home: Path, waiter: Path) -> None:
    for row in _rows(home, waiter):
        assert (row.queue_capacity, row.queue_capacity_urgency) == (24, 3)
        assert (row.wait_priority, row.wait_priority_urgency) == (10, 3)
        assert row.queue_capacity_bounded and not row.queue_limit_is_typed
        assert row.queue_capacity_role is None
        refresh_runner_slot_context([row], effective_limit=float(LIMIT))
        assert (row.queue_capacity, row.queue_capacity_urgency) == (28, 3)
        assert row.wait_runners == 28


def test_a_row_keeps_the_saved_limit_while_the_levels_are_broken(
    home: Path, urgent: UrgentMachine, waiter: Path
) -> None:
    urgent.write_text("urgency: [unclosed\n")
    for row in _rows(home, waiter):
        refresh_runner_slot_context([row], effective_limit=float(LIMIT))
        assert (row.queue_capacity, row.queue_capacity_urgency) == (24, 3)


def test_a_loaded_row_and_a_refreshed_one_need_no_new_snapshot(
    home: Path, waiter: Path
) -> None:
    from sase.ace.tui.actions.agents._loading_delta_slots import _capacity_inputs

    loaded, live, _ = _rows(home, waiter)
    refresh_runner_slot_context([live], effective_limit=float(LIMIT))
    assert live.queue_capacity != loaded.queue_capacity
    assert _capacity_inputs(live) == _capacity_inputs(loaded)
    live.set_queue_capacity(28, explicit=True)
    assert _capacity_inputs(live) != _capacity_inputs(loaded)


def test_the_capacity_report_and_its_lanes_use_the_current_limit(waiter: Path) -> None:
    def report() -> Any:
        return machine_capacity_report_from_records(
            collect_runner_slot_records(),
            lambda _record: True,
            now=0.0,
            token="t",
            scanned_at=0.0,
            scan_current=True,
            limit=EffectiveRunnerLimitSnapshot(
                configured_limit=LIMIT, temporary_override=None, captured_at=0.0
            ),
        )

    found = report()
    (waiting,) = found.waiters
    assert (waiting["queue_capacity"], waiting["admission_limit"]) == (28, 28.0)
    inputs = {record.artifact_dir: record for record in found.record_inputs}
    assert inputs[str(waiter)].authored_queue_capacity == 28
    assert [lane.label for lane in capacity_view(found).queue_lanes] == ["28"]


def test_the_agent_list_shows_the_current_limit(home: Path, waiter: Path) -> None:
    from sase.integrations import agent_list_entries as entries_module

    with (
        patch.object(entries_module, "get_max_running_agents", return_value=LIMIT),
        patch("sase.agent.running.is_process_alive", return_value=True, create=True),
    ):
        entries = {
            entry.artifacts_dir: entry for entry in entries_module.agent_list_entries()
        }
    wait = entries[str(waiter)].wait
    assert (wait.queue_capacity, wait.wait_runners) == (28, 28)
    assert wait.queue_capacity_explicit
    assert wait.wait_priority == 10
    assert wait.runner_admission_limit == 28


# -- a running turn that asks for a role --------------------------------------


@pytest.mark.parametrize(
    ("level", "granted"), [({}, False), ({"urgency_level": 0}, True)]
)
def test_a_growing_turn_is_held_to_its_level(
    home: Path, level: dict[str, Any], granted: bool
) -> None:
    from tests._queue_role_weight_helpers import planner
    from tests._role_request_helpers import ask

    asking = planner(home, agent_role="planner", **level)
    busy(home, 30)
    with (
        machine(LIMIT),
        patch("sase.axe.role_grant.get_max_running_agents", return_value=LIMIT),
    ):
        ask(asking)
    grant = read_role_grant(read_turn(asking))
    assert (grant is not None and grant["how"] == GRANTED_AT_ONCE) is granted
