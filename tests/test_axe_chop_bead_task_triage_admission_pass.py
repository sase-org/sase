"""The admission pass reads fresh facts and limits new starts under load."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call

import pytest

import sase.scripts._bead_task_triage_admission as admission
import sase.scripts._bead_task_triage_reconcile as task_triage
from sase.bead import approved_launch as api
from sase.bead import config as bead_config
from sase.bead.model import Status
from sase.core.agent_scan_wire import AgentArtifactScanOptionsWire
from sase.core.paths import sase_projects_dir
from sase.feature_flags.snapshot import override_flags
from tests._axe_chop_bead_task_triage_admission_helpers import (
    BEAD,
    PROJECT,
    add_grant,
    admission_stubs_fixture,  # noqa: F401 (registers the admission fixture)
    agent_record,
    fresh_report,
    open_task,
)
from tests._axe_chop_bead_task_triage_helpers import make_runtime, patch_project


def _options(*projects: str) -> AgentArtifactScanOptionsWire:
    return AgentArtifactScanOptionsWire(
        only_projects=projects,
        include_done_markers=False,
        include_prompt_step_markers=False,
        include_raw_prompt_snippets=False,
        include_workflow_state=False,
        include_waiting=False,
    )


@pytest.mark.parametrize("terminal", ["launched", "released"])
def test_terminal_reservations_skip_admission_facts(
    gate_home: Path, monkeypatch: pytest.MonkeyPatch, _admission_stubs, terminal: str
) -> None:
    stubs = _admission_stubs
    patch_project(monkeypatch, gate_home, [])
    runtime = make_runtime(gate_home)
    task = open_task()
    stubs.issues.append(task)
    add_grant()
    fresh_report()

    with override_flags(approved_launch=True):
        task_triage._run(runtime)
        assert api.reservation(PROJECT, "req-1")["state"] == "submitted"
        if terminal == "launched":
            stubs.records.append(agent_record())
        else:
            task.status = Status.CLOSED
        assert task_triage._run(runtime).counters["admission_retired"] == 1
        assert api.reservation(PROJECT, "req-1")["state"] == terminal
        assert api.status()["grants"][0]["state"] == "retired"

        stubs.read.reset_mock()
        stubs.scan.reset_mock()
        idle = task_triage._run(runtime)
    stubs.read.assert_not_called()
    stubs.scan.assert_not_called()
    with override_flags(approved_launch=False):
        baseline = task_triage._run(runtime)
    assert idle.summary == baseline.summary
    assert idle.counters == baseline.counters
    assert idle.reason == "no_triage_changes"

    payload = admission.collect_dry_run_input([(PROJECT, gate_home)])
    stubs.read.assert_called_once_with(gate_home)
    stubs.scan.assert_not_called()
    assert payload["launch_proofs"] == []
    assert payload["project_beads"][0]["project"] == PROJECT
    assert payload["reservations"][0]["state"] == terminal


def test_dry_run_reads_all_stores_but_scans_only_grant_projects(
    _admission_stubs,
) -> None:
    add_grant(project="A")
    add_grant("other", "req-2", project="A")

    payload = admission.collect_dry_run_input([("A", "a"), ("B", "b")])

    assert [row["project"] for row in payload["project_beads"]] == ["A", "B"]
    assert len(payload["launch_proofs"]) == 2
    _admission_stubs.scan.assert_called_once_with(sase_projects_dir(), _options("A"))


def test_refresh_shrinks_scan_scope_and_stops_reads_after_last_retirement(
    gate_home: Path, _admission_stubs
) -> None:
    add_grant("b-1", "req-2", project="B")
    add_grant("a-1", project="A")
    fresh_report()
    closed_a = open_task("a-1")
    closed_b = open_task("b-1")
    closed_a.status = closed_b.status = Status.CLOSED
    stubs = _admission_stubs
    stubs.read.side_effect = [[closed_a], [open_task("b-1")], [closed_a], [closed_b]]

    with override_flags(approved_launch=True):
        counters = admission.run_approved_launch_admission(
            make_runtime(gate_home), inventory_stores=[("A", "a"), ("B", "b")]
        )

    assert counters == {"admission_retired": 2}
    assert stubs.submitted == []
    assert stubs.read.call_args_list == [call("a"), call("b")] * 2
    assert stubs.scan.call_args_list == [
        call(sase_projects_dir(), _options("A", "B")),
        call(sase_projects_dir(), _options("B")),
    ]


def test_second_walk_failure_keeps_first_admission_and_stops_before_reserve(
    gate_home: Path, monkeypatch: pytest.MonkeyPatch, _admission_stubs
) -> None:
    stubs = _admission_stubs
    stubs.issues.extend([open_task(), open_task("sase-task.2")])
    add_grant()
    add_grant("sase-task.2", "req-2")
    fresh_report()
    stubs.scan.side_effect = [SimpleNamespace(records=[]), OSError("walk failed")]
    runtime = make_runtime(gate_home)
    warnings: list[str] = []
    monkeypatch.setattr(runtime.log, "warning", warnings.append)

    with override_flags(approved_launch=True):
        counters = admission.run_approved_launch_admission(
            runtime, inventory_stores=[(PROJECT, gate_home)]
        )

    assert counters == {"admitted": 1}
    assert (
        stubs.scan.call_args_list == [call(sase_projects_dir(), _options(PROJECT))] * 2
    )
    assert any("launch proof scan failed: walk failed" in line for line in warnings)
    assert stubs.submitted == [(PROJECT, BEAD)]
    assert api.reservation(PROJECT, "req-1")["state"] == "submitted"
    assert api.reservation(PROJECT, "req-2") is None


def test_open_bead_proven_by_marker_presence_outside_ace_run(
    gate_home: Path, _admission_stubs
) -> None:
    stubs = _admission_stubs
    stubs.issues.append(open_task())
    add_grant()
    fresh_report()
    stores = [(PROJECT, gate_home)]
    runtime = make_runtime(gate_home)

    with override_flags(approved_launch=True):
        admission.run_approved_launch_admission(runtime, inventory_stores=stores)
        stubs.records.extend(
            [
                agent_record(done=True, project="other"),
                agent_record(done=True, bead_id=None),
                agent_record(done=True, bead_id=""),
            ]
        )
        held = admission.run_approved_launch_admission(runtime, inventory_stores=stores)
        assert held == {"admission_held": 1}
        assert api.reservation(PROJECT, "req-1")["state"] == "submitted"

        stubs.records.append(agent_record(done=True))
        proofs = admission.collect_dry_run_input(stores)["launch_proofs"]
        assert proofs == [
            {
                "project": PROJECT,
                "bead_id": BEAD,
                "live_agent_named_bead": False,
                "done_marker_exists": True,
            }
        ]
        retired = admission.run_approved_launch_admission(
            runtime, inventory_stores=stores
        )

    assert retired == {"admission_retired": 1}
    assert api.reservation(PROJECT, "req-1")["state"] == "launched"
    assert stubs.submitted == [(PROJECT, BEAD)]


def test_budget_spent_before_first_reservation_defers_all_eligible_until_next_pass(
    gate_home: Path, monkeypatch: pytest.MonkeyPatch, _admission_stubs
) -> None:
    stubs = _admission_stubs
    stubs.issues.extend([open_task(), open_task("sase-task.2")])
    add_grant()
    add_grant("sase-task.2", "req-2")
    fresh_report()
    stores = [(PROJECT, gate_home)]
    runtime = make_runtime(gate_home)
    messages: list[str] = []
    monkeypatch.setattr(runtime.log, "info", messages.append)

    with override_flags(approved_launch=True), monkeypatch.context() as patch:
        patch.setattr(admission, "monotonic", Mock(side_effect=[100.0, 146.0]))
        counters = admission.run_approved_launch_admission(
            runtime, inventory_stores=stores
        )
        assert counters == {"admission_deferred": 2}
        assert messages == [
            "[bead_task_triage] approved launch: pass budget (45s) spent; "
            "remaining grants wait for the next pass"
        ]
        assert stubs.submitted == []
        snapshot = api.status()
        assert snapshot["reservations"] == []
        assert [grant["state"] for grant in snapshot["grants"]] == ["granted"] * 2
        dry_run = admission.collect_dry_run_input(stores)
        assert [row["verdict"] for row in api.evaluate(dry_run)] == ["admit"] * 2

    with override_flags(approved_launch=True):
        resumed = admission.run_approved_launch_admission(
            runtime, inventory_stores=stores
        )
    assert resumed["admitted"] == 2
    assert stubs.submitted == [(PROJECT, BEAD), (PROJECT, "sase-task.2")]


def test_budget_reached_during_submit_finishes_ack_and_defers_only_next_start(
    gate_home: Path, monkeypatch: pytest.MonkeyPatch, _admission_stubs
) -> None:
    stubs = _admission_stubs
    closed = open_task("sase-task.3")
    closed.status = Status.CLOSED
    stubs.issues.extend([open_task(), open_task("sase-task.2"), closed])
    add_grant()
    add_grant("sase-task.2", "req-2")
    add_grant("sase-task.3", "req-3")
    fresh_report()
    monkeypatch.setattr(bead_config, "get_approved_launch_tick_cap", lambda: 5)
    monkeypatch.setattr(bead_config, "get_approved_launch_daily_cap", lambda: 10)
    now = 123.0
    monkeypatch.setattr(admission, "monotonic", lambda: now)
    submit = admission._submit_task_launch

    def _slow_submit(
        project: str, bead_id: str, before_submit: Callable[[str], None]
    ) -> SimpleNamespace:
        nonlocal now
        now += 45.0
        return submit(project, bead_id, before_submit)

    monkeypatch.setattr(admission, "_submit_task_launch", _slow_submit)
    with override_flags(approved_launch=True):
        counters = admission.run_approved_launch_admission(
            make_runtime(gate_home), inventory_stores=[(PROJECT, gate_home)]
        )

    assert counters == {
        "admitted": 1,
        "admission_held": 1,  # The first submission now awaits proof.
        "admission_deferred": 1,
        "admission_retired": 1,
    }
    assert stubs.submitted == [(PROJECT, BEAD)]
    first = api.reservation(PROJECT, "req-1")
    assert first["state"] == "submitted"
    assert first["proc_id"] == "proc-1"
    assert api.reservation(PROJECT, "req-2") is None
    assert sum(row["count"] for row in api.status()["daily_counts"]) == 1


def test_budget_adds_only_unreserved_admits_to_existing_deferrals(
    gate_home: Path, monkeypatch: pytest.MonkeyPatch, _admission_stubs
) -> None:
    # Supply mixed verdicts so an evaluator deferral and a budget deferral
    # coexist even though the current tick cap applies to the whole pass.
    for number in range(1, 5):
        add_grant(f"sase-task.{number}", f"req-{number}")
    admission._reserve(PROJECT, "req-4", "sase-task.4", api.current_time_unix())
    decisions = [
        {"project": PROJECT, "request_id": f"req-{number}", "verdict": verdict}
        for number, verdict in enumerate(("hold", "defer", "admit", "admit"), start=1)
    ]
    monkeypatch.setattr(admission, "evaluate", Mock(return_value=decisions))
    monkeypatch.setattr(admission, "monotonic", Mock(side_effect=[0.0, 45.0]))
    with override_flags(approved_launch=True):
        counters = admission.run_approved_launch_admission(
            make_runtime(gate_home), inventory_stores=[(PROJECT, gate_home)]
        )
    assert counters == {"admission_held": 1, "admission_deferred": 2}
    assert _admission_stubs.submitted == []
    assert api.reservation(PROJECT, "req-3") is None
