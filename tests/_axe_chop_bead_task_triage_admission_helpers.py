"""Shared journal and launch fixtures for approved-launch admission tests."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

import sase.scripts._bead_task_triage_admission as admission
import sase.scripts._bead_task_triage_reconcile as task_triage
from sase.bead import approved_launch as api
from sase.bead import work_liveness
from sase.bead.model import Issue, Status
from sase.core import agent_scan_facade
from sase.core.agent_scan_wire import AgentArtifactRecordWire, AgentMetaWire
from tests._axe_chop_bead_task_triage_helpers import make_runtime, make_task

BEAD = "sase-task.1"
PROJECT = "sase"


def open_task(bead_id: str = BEAD) -> Issue:
    task = make_task(bead_id)
    task.status = Status.OPEN
    return task


def agent_record(
    *,
    project: str = PROJECT,
    bead_id: str | None = BEAD,
    done: bool = False,
) -> AgentArtifactRecordWire:
    return AgentArtifactRecordWire(
        project_name=project,
        project_dir=f"/{project}",
        project_file=f"/{project}/{project}.sase",
        workflow_dir_name="workflow-test" if done else "ace-run",
        artifact_dir=f"/{project}/artifacts",
        timestamp="20261220120000",
        agent_meta=AgentMetaWire(name="agent-1", bead_id=bead_id)
        if bead_id is not None
        else None,
        has_done_marker=done,
        done=None,
    )


@pytest.fixture(name="_admission_stubs")
def admission_stubs_fixture(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """Keep the real proof derivation, evaluator and test journal."""
    issues: list[Issue] = []
    submitted: list[tuple[str, str]] = []
    records: list[AgentArtifactRecordWire] = []
    read = Mock(side_effect=lambda _store: list(issues))
    scan = Mock(return_value=SimpleNamespace(records=records))
    monkeypatch.setattr(admission, "_list_project_issues", read)
    monkeypatch.setattr(agent_scan_facade, "scan_agent_artifacts", scan)
    monkeypatch.setattr(work_liveness, "is_process_alive", lambda *_: True)

    def _fake_submit(
        project: str, bead_id: str, before_submit: Callable[[str], None]
    ) -> Any:
        proc_id = f"proc-{len(submitted) + 1}"
        before_submit(proc_id)
        submitted.append((project, bead_id))
        return SimpleNamespace(proc_id=proc_id)

    monkeypatch.setattr(admission, "_submit_task_launch", _fake_submit)
    return SimpleNamespace(
        issues=issues, submitted=submitted, records=records, read=read, scan=scan
    )


def add_grant(
    bead_id: str = BEAD,
    request_id: str = "req-1",
    *,
    project: str = PROJECT,
    **overrides: Any,
) -> dict[str, Any]:
    values = {
        "generation": 1,
        "via": "bob-tag",
        "by": "bridge:test",
    }
    values.update(overrides)
    return api.grant(project, bead_id, request_id=request_id, **values)


def fresh_report(**overrides: Any) -> dict[str, Any]:
    values = {"intake": "on", "unreviewed": 0}
    values.update(overrides)
    return api.report_source("bob-tag", **values)


def run_tick(gate_home: Path) -> Any:
    """Run one full bead_task_triage tick."""
    return task_triage._run(make_runtime(gate_home))
