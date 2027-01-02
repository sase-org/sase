"""Lists, details and waits agree with the Agents tab about stopped turns."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from sase.ace.dismissed_agents import (
    rebuild_dismissed_bundle_index,
    save_dismissed_bundle,
)
from sase.ace.tui.models._agent_runner_slot_capacity import (
    container_is_genuinely_occupying,
)
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_status import (
    DISMISSABLE_STATUSES,
    is_revertable_agent_status,
    is_unread_completed_status,
)
from sase.agent._restart_preview import _preview_status
from sase.agent.names import NamedAgent
from sase.agents import cli_show
from sase.core.wait_dependency_resolution import (
    build_wait_dependency_index,
    dependency_resolution_status,
)
from sase.integrations.agent_list_entries import agent_list_entries
from sase.integrations.editor_helpers import agent_catalog_response
from sase.integrations.mobile_agents import _list_mobile_agents
from tests._stopped_turn_helpers import (
    CANCELED_DONE,
    KILL_ERROR,
    LOADERS,
    REASON,
    ROOT,
    SECOND,
    canceled_turn_done,
    turn_row,
    write_turn,
)
from tests.ace.tui.models.test_monitor_roster_capacity import projects as projects

_COMPLETED = {"outcome": "completed"}


def _write_canceled(projects: Path, role: str, *, parent: str | None) -> Path:
    turn_meta = {
        f"{role}_id": f"{role}-1",
        f"{role}_state": "stopped",
        f"{role}_start_status": "WAITING",
        f"{role}_stop_status": "SETTLED",
    }
    is_turn = role in {"monitor", "gate"}
    return write_turn(
        projects,
        SECOND,
        name=f"demo--{role}",
        session="demo",
        role=role,
        parent=parent,
        done=canceled_turn_done(role) if is_turn else CANCELED_DONE,
        workflow="failed",
        meta={
            "pid": 99999,
            "role_suffix": f"--{role}",
            **(turn_meta if is_turn else {}),
        },
    )


def _write_follow_up(projects: Path, role: str) -> Path:
    """Write a finished starter and the canceled member that followed it."""
    write_turn(projects, ROOT, name="demo", session="demo", done=_COMPLETED)
    return _write_canceled(projects, role, parent=ROOT)


@pytest.mark.parametrize("role", ["code", "gate", "monitor"])
def test_lists_show_a_canceled_member(projects: Path, role: str) -> None:
    _write_follow_up(projects, role)
    name = f"demo--{role}"

    entries = {entry.name: entry for entry in agent_list_entries(include_recent=True)}
    entry = entries[name]
    assert (entry.status, entry.status_bucket) == ("CANCELED", "Done")
    assert entry.error is None
    assert entry.traceback is None
    assert entries["demo"].status == "DONE"
    assert name not in {row.name for row in agent_list_entries()}
    # A dead runner that a stop left behind takes no slot.
    assert all(row.wait.runner_slots_in_use in {None, 0} for row in entries.values())

    mobile = _list_mobile_agents({"schema_version": 1, "include_recent": True})
    [summary] = [row for row in mobile["agents"] if row["name"] == name]
    assert summary["status"].upper() == "CANCELED"
    assert summary["actions"]["can_kill"] is False

    catalog = agent_catalog_response({"schema_version": 1})
    statuses = {
        row["name"]: row["status"] for row in catalog["entries"] if row.get("status")
    }
    assert statuses[name] == "CANCELED"


@pytest.mark.parametrize(
    ("done", "expected"),
    [
        (CANCELED_DONE, "CANCELED"),
        (canceled_turn_done("gate"), "CANCELED"),
        ({"outcome": "stopped"}, "STOPPED"),
        ({"outcome": "completed", "repeat_stopped": True}, "STOPPED"),
        ({"outcome": "failed", "error": KILL_ERROR}, "DONE (failed)"),
    ],
)
@pytest.mark.parametrize("found_done", [True, False])
def test_show_prints_the_stop_and_its_reason(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    done: dict[str, Any],
    expected: str,
    found_done: bool,
) -> None:
    (tmp_path / "agent_meta.json").write_text("{}", encoding="utf-8")
    (tmp_path / "done.json").write_text(json.dumps(done), encoding="utf-8")
    agent = NamedAgent(
        name="demo",
        artifacts_dir=str(tmp_path),
        is_done=found_done,
        outcome=done["outcome"] if found_done else None,
    )
    monkeypatch.setattr(cli_show, "find_named_agent", lambda _name: agent)
    monkeypatch.setattr(cli_show, "live_list_entry_for_dir", lambda *_a, **_k: None)
    monkeypatch.setenv("COLUMNS", "200")
    cli_show.handle_agents_show(argparse.Namespace(name="demo"))
    out = capsys.readouterr().out
    assert f"Status: {expected}" in out
    assert (f"Stop reason: {REASON}" in out) is ("stop_reason" in done)


@pytest.mark.parametrize(
    ("done", "expected"),
    [
        (CANCELED_DONE, "CANCELED"),
        ({"outcome": "stopped"}, "STOPPED"),
        ({"outcome": "failed"}, "FAILED"),
        (_COMPLETED, "DONE"),
    ],
)
def test_restart_preview_status(
    tmp_path: Path, done: dict[str, Any], expected: str
) -> None:
    agent = NamedAgent("demo", str(tmp_path), is_done=True, outcome=done["outcome"])
    assert _preview_status(agent, tmp_path, done) == expected


def test_status_rules_differ_from_a_skipped_slot() -> None:
    assert "CANCELED" in DISMISSABLE_STATUSES
    assert not is_unread_completed_status("CANCELED")
    assert is_revertable_agent_status("CANCELED")
    assert is_unread_completed_status("STOPPED")
    assert not is_revertable_agent_status("STOPPED")


def test_dead_runner_of_a_canceled_row_takes_no_slot(projects: Path) -> None:
    write_turn(
        projects,
        ROOT,
        name="demo",
        done=CANCELED_DONE,
        workflow="running",
        meta={"pid": 99999},
    )
    row = turn_row(LOADERS["index"](projects), ROOT)
    assert row.status in DISMISSABLE_STATUSES
    assert not container_is_genuinely_occupying(row)


def _wait_results(projects: Path, directory: Path, name: str) -> tuple[bool, bool]:
    index = build_wait_dependency_index("demo", projects_root=projects)
    dependency = {
        "project_name": "demo",
        "timestamp": directory.name,
        "artifact_dir": str(directory),
        "name": name,
    }
    return (
        index.is_resolved(name),
        dependency_resolution_status(index, [], [dependency]).resolved,
    )


def _archived_outcome(projects: Path, directory: Path) -> str | None:
    index = build_wait_dependency_index("demo", projects_root=projects)
    completion = index.artifacts_by_dir[str(directory)].archived_completion
    return completion.outcome if completion is not None else None


def _dismiss(row: Agent, directory: Path) -> None:
    """Archive the row and drop the marker that proved how it ended."""
    assert save_dismissed_bundle(row)
    rebuild_dismissed_bundle_index()
    (directory / "done.json").unlink()


@pytest.mark.parametrize(
    ("role", "satisfies"), [("code", False), ("monitor", True), ("gate", True)]
)
@pytest.mark.parametrize("loader", ["full", "index"])
def test_dismissal_keeps_the_wait_result(
    projects: Path,
    monkeypatch: pytest.MonkeyPatch,
    role: str,
    satisfies: bool,
    loader: str,
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: projects.parent.parent))
    # Waits only read the archive for top-level rows.
    directory = _write_canceled(projects, role, parent=None)
    name = f"demo--{role}"
    row = turn_row(LOADERS[loader](projects), SECOND)
    assert row.status == "CANCELED"

    before = _wait_results(projects, directory, name)
    assert before == (satisfies, satisfies)
    _dismiss(row, directory)
    assert _wait_results(projects, directory, name) == before
    assert _archived_outcome(projects, directory) == (
        "completed" if satisfies else "stopped"
    )


@pytest.mark.parametrize("role", ["monitor", "gate"])
def test_dismissed_session_that_mirrors_a_canceled_turn(
    projects: Path, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: projects.parent.parent))
    _write_follow_up(projects, role)
    directory = projects / "demo/artifacts/ace-run" / ROOT
    row = turn_row(LOADERS["index"](projects), ROOT)
    assert row.status == "CANCELED"

    before = _wait_results(projects, directory, "demo")
    _dismiss(row, directory)
    assert _wait_results(projects, directory, "demo") == before
    assert _archived_outcome(projects, directory) == "completed"
