"""The ``reboot_recovery`` job around the recovery pass."""

from __future__ import annotations

import json
from collections.abc import Iterator
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any
import tomllib

import pytest

from sase.chops.sdk import ChopResultBuilder
from sase.core.machine_restart_facade import begin_planned_restart
from sase.main.parser import create_parser
from sase.main.reboot_handler import handle_reboot_command
from sase.notification_gates.durability import file_lock
from sase.reboot.errors import RebootStateMoved, RebootStoreError
from sase.reboot.owner import own_reboot
from sase.reboot.readiness import Readiness
from sase.reboot.recovery import RecoveryPass
from sase.scripts import sase_chop_reboot_recovery as job
from tests._epic_rearm_job_helpers import make_runtime
from tests._reboot_helpers import Agents, Machine

pytestmark = pytest.mark.filterwarnings("ignore:.*fork:DeprecationWarning")


@pytest.fixture
def machine(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Machine]:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    machine = Machine(monkeypatch)
    machine.restart("a")
    machine.now += 3600
    yield machine


def _run(state_dir: Path, *, dry_run: bool = False) -> ChopResultBuilder:
    result = job._run(make_runtime(state_dir, dry_run=dry_run))
    assert isinstance(result, ChopResultBuilder)
    return result


def _counts(result: ChopResultBuilder) -> dict[str, Any]:
    return {name: count for name, count in result.counters.items() if count}


def test_the_entry_point_is_the_job() -> None:
    project = Path(__file__).parents[1] / "pyproject.toml"
    scripts = tomllib.loads(project.read_text(encoding="utf-8"))["project"]["scripts"]

    target = scripts["sase_job_reboot_recovery"]

    assert EntryPoint("job", target, "console_scripts").load() is job.main


def test_an_idle_tick(machine: Machine, tmp_path: Path) -> None:
    before = machine.store.path.read_bytes()

    result = _run(tmp_path)

    assert (result.reason, _counts(result)) == ("nothing_to_recover", {})
    assert machine.store.path.read_bytes() == before


def test_a_dry_run_changes_nothing(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = Agents(machine, tmp_path).waiting("waiting")
    for question in ("of_git", "of_provider", "of_beads"):
        monkeypatch.setattr(
            Readiness, question, lambda *_args: pytest.fail("a dry run asks nobody")
        )

    def files() -> dict[Path, bytes]:
        return {
            path: path.read_bytes()
            for path in (tmp_path / ".sase").rglob("*")
            if path.is_file()
        }

    machine.boot("b")
    before = files()
    # The boot is not noted yet, and a dry run does not do that either.
    assert _run(tmp_path / "state", dry_run=True).reason == "dry_run"
    assert files() == before

    assert machine.store.observe_boot().unhandled_boot_ids == ("a",)
    before = files()
    result = _run(tmp_path / "state", dry_run=True)
    assert (result.reason, _counts(result)) == ("dry_run", {"boots_left": 1})
    assert files() == before

    assert machine.scan().complete
    before = files()
    assert _counts(_run(tmp_path / "state", dry_run=True)) == {"pending": 1}
    assert files() == before and turn.is_dir()


def test_a_tick_says_what_agents_wait_for(
    machine: Machine,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    agents = Agents(machine, tmp_path)
    for name, workspace in (("one", 12), ("two", 13)):
        agents.waiting(name, workspace=workspace, llm_provider="claude")
    machine.boot("b")
    monkeypatch.setattr(
        Readiness, "of_provider", lambda *_args: "claude is not logged in"
    )

    result = _run(tmp_path)

    assert _counts(result) == {"decided": 2, "waiting": 2, "pending": 2}
    assert "2 agent(s) wait: claude is not logged in" in capsys.readouterr().out


def test_two_ticks_do_not_work_side_by_side(machine: Machine, tmp_path: Path) -> None:
    with file_lock(tmp_path / job._LOCK_FILENAME, timeout=0.0):
        assert _run(tmp_path).reason == "already_running"


def test_a_planned_restart_that_did_not_happen(
    machine: Machine, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with machine.store.change(None) as change:
        change.begin_restart(
            begin_planned_restart(
                restart_id="planned",
                host="athena",
                boot_id="a",
                at=machine.now,
                previous=None,
            )
        )
    with own_reboot(machine.store):
        result = _run(tmp_path)
        assert (result.reason, _counts(result)) == ("reboot_under_way", {})
        status = create_parser(only="reboot").parse_args(["reboot", "status", "-j"])
        capsys.readouterr()
        assert handle_reboot_command(status) == 0
        shown = json.loads(capsys.readouterr().out)
        assert shown["status"] == "preparing" and shown["note"] is None
        assert "calls the restart off" in shown["next_step"]

    assert _counts(_run(tmp_path)) == {"canceled": 1}
    assert _run(tmp_path).reason == "nothing_to_recover"
    status = create_parser(only="reboot").parse_args(["reboot", "status"])
    capsys.readouterr()
    assert handle_reboot_command(status) == 0
    text = capsys.readouterr().out
    assert "canceled" in text and "The reboot command ended early." in text


def test_another_process_was_faster(
    machine: Machine, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def moved(*_args: object, **_options: object) -> RecoveryPass:
        raise RebootStateMoved("the newest restart is boot-c, not boot-b")

    monkeypatch.setattr(job, "recover", moved)

    assert _run(tmp_path).reason == "busy"


def test_state_that_nobody_can_read_fails_the_job(
    machine: Machine, tmp_path: Path
) -> None:
    machine.store.path.write_text("{", encoding="utf-8")

    with pytest.raises(RebootStoreError):
        _run(tmp_path)


def test_a_machine_that_does_not_name_its_boot(
    machine: Machine, tmp_path: Path
) -> None:
    machine.boot_id = ""

    assert _run(tmp_path).reason == "no_boot_id"
