"""Which dead agents the stale-running sweep settles, frees, or leaves alone."""

from __future__ import annotations

import json
import os
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sase.ace.scheduler import _stale_running_cut_off as cut_off_sweep
from sase.ace.scheduler.stale_running_cleanup import cleanup_stale_running_entries
from sase.ace.tui.models._loaders._running_loaders import resolve_running_field_claims
from sase.agent._user_kill_intent import write_user_kill_intent
from sase.agent.cut_off import CutOffRun, cut_off_notes, save_cut_off_note
from sase.core.process_identity import current_boot_id, process_identity_token
from sase.core.paths import sase_projects_dir
from sase.running_field import WorkspaceClaim, get_claimed_workspaces

PROJECT = "proj"
#: No process has this PID, whatever the machine is doing.
DEAD_PID = 2**22 + 7
EARLIER_BOOT = "an-earlier-boot:123"


class Agent:
    """The records of one agent whose process is gone."""

    def __init__(self, *, identity: str | None = None, **meta: Any) -> None:
        self.timestamp = datetime.now().strftime("%Y%m%d%H%M%S")
        month, day = self.timestamp[:6], self.timestamp[6:8]
        project = sase_projects_dir() / PROJECT
        self.project_file = str(project / f"{PROJECT}.sase")
        self.directory = (
            project / "artifacts" / "ace-run" / month / day / self.timestamp
        )
        self.directory.mkdir(parents=True)
        self.write(
            "agent_meta.json",
            {
                "name": "worker",
                "pid": DEAD_PID,
                "process_identity": identity or f"{current_boot_id()}:123",
                "cl_name": PROJECT,
                **meta,
            },
        )
        self.claim(self.timestamp)

    def write(self, name: str, payload: object) -> None:
        (self.directory / name).write_text(json.dumps(payload), encoding="utf-8")

    def claim(self, timestamp: str) -> None:
        row = WorkspaceClaim(12, "ace(run)-1", PROJECT, DEAD_PID, timestamp)
        Path(self.project_file).write_text(
            f"NAME: {PROJECT}\n\nRUNNING:\n{row.to_line()}\n", encoding="utf-8"
        )

    def note(self, **changes: Any) -> CutOffRun:
        meta = json.loads((self.directory / "agent_meta.json").read_text())
        run = CutOffRun(
            project_file=self.project_file,
            artifacts_dir=str(self.directory),
            turn_dir=str(self.directory),
            cl_name=PROJECT,
            pid=DEAD_PID,
            process_identity=meta["process_identity"],
            signalled_at=1_000_000.0,
        )
        run = replace(run, **changes)
        assert save_cut_off_note(run)
        return run

    @property
    def outcome(self) -> tuple[str, str | None] | None:
        path = self.directory / "done.json"
        if not path.exists():
            return None
        done = json.loads(path.read_text())
        return done["outcome"], done.get("kill_source")

    @property
    def claimed(self) -> bool:
        return bool(get_claimed_workspaces(self.project_file))


WORKING = {"run_started_at": "2026-12-26T12:00:00+00:00"}
KILLED = ("killed", "external")


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))


@pytest.mark.parametrize("meta", [WORKING, {}], ids=["working", "waiting"])
def test_silent_death_in_this_boot_is_settled(meta: dict[str, Any]) -> None:
    agent = Agent(**meta)
    agent.write("waiting.json", {"waiting_for": ["x"]})

    assert cleanup_stale_running_entries() == 1

    assert agent.outcome == KILLED and not agent.claimed
    assert not (agent.directory / "waiting.json").exists()


def test_epic_waiter_that_crashed_is_left_to_the_epic_rearm_notice() -> None:
    agent = Agent(name="proj-7.1", agent_clan="proj-7", clan_tribe="epic")
    agent.write("waiting.json", {"waiting_for": ["x"]})

    assert cleanup_stale_running_entries() == 1

    assert agent.outcome is None and not agent.claimed
    assert (agent.directory / "waiting.json").exists()


def test_waiter_of_an_earlier_boot_keeps_its_claim_until_the_ttl() -> None:
    agent = Agent(identity=EARLIER_BOOT)
    agent.write("waiting.json", {"waiting_for": ["x"]})
    agent.note()

    assert cleanup_stale_running_entries() == 0
    assert agent.outcome is None and agent.claimed
    assert cut_off_notes() == []

    old = (datetime.now() - timedelta(days=30)).strftime("%Y%m%d%H%M%S")
    moved = agent.directory.parents[2] / old[:6] / old[6:8] / old
    moved.parent.mkdir(parents=True, exist_ok=True)
    agent.directory.rename(moved)
    agent.claim(old)
    assert cleanup_stale_running_entries() == 1
    assert not agent.claimed


def test_silent_death_of_a_working_agent_in_an_earlier_boot_only_frees_it() -> None:
    """Agents that died in reboots before this shipped must not turn up again."""
    agent = Agent(identity=EARLIER_BOOT, **WORKING)

    assert cleanup_stale_running_entries() == 1

    assert agent.outcome is None and not agent.claimed


@pytest.mark.parametrize("noted", [True, False])
def test_stop_that_somebody_asked_for_gets_no_result_here(noted: bool) -> None:
    agent = Agent(**WORKING)
    write_user_kill_intent(agent.directory, pid=DEAD_PID, source="test")
    if noted:
        agent.note()

    assert cleanup_stale_running_entries() == 1

    assert agent.outcome is None and not agent.claimed
    assert cut_off_notes() == []


def test_existing_result_stands() -> None:
    agent = Agent(**WORKING)
    agent.write("done.json", {"outcome": "completed"})
    agent.note()

    assert cleanup_stale_running_entries() == 1

    assert agent.outcome == ("completed", None)
    assert "stopped_at" not in json.loads(
        (agent.directory / "agent_meta.json").read_text()
    )
    assert cut_off_notes() == []


def test_note_waits_while_the_runner_is_still_exiting() -> None:
    agent = Agent(**WORKING)
    agent.note(pid=os.getpid(), process_identity=process_identity_token(os.getpid()))

    cleanup_stale_running_entries()

    assert agent.outcome is None and agent.claimed
    assert len(cut_off_notes()) == 1


def test_later_turn_and_first_turn_both_get_the_result() -> None:
    agent = Agent(**WORKING)
    later = agent.directory.with_name("20260101000000")
    later.mkdir()
    (later / "agent_meta.json").write_text(json.dumps({"name": "worker--code"}))
    agent.note(turn_dir=str(later), evidence={"oom_kill_delta": 2})

    cleanup_stale_running_entries()

    assert agent.outcome == KILLED
    done = json.loads((later / "done.json").read_text())
    assert (done["name"], done["outcome"]) == ("worker--code", "killed")
    assert done["kill_evidence"] == {"oom_kill_delta": 2}
    assert done["finished_at"] == 1_000_000.0


def test_auto_dismissed_agent_is_dismissed(monkeypatch: pytest.MonkeyPatch) -> None:
    dismissed: list[tuple[str, str]] = []
    monkeypatch.setattr(
        "sase.axe.run_agent_runner_lifecycle.auto_dismiss_completed_agent",
        lambda *args: dismissed.append(args),
    )
    agent = Agent(**WORKING)
    agent.note(auto_dismiss=True)

    cleanup_stale_running_entries()

    assert dismissed == [(PROJECT, agent.timestamp)]


def test_failed_settlement_is_tried_again(monkeypatch: pytest.MonkeyPatch) -> None:
    agent = Agent(**WORKING)
    agent.note()
    lines: list[str] = []

    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(
            "sase.axe.run_agent_exec_markers.write_done_marker_and_update_index", fail
        )
        cleanup_stale_running_entries(lambda line, _style: lines.append(line))
    assert agent.outcome is None and agent.claimed
    assert "disk full" in lines[0]

    assert cleanup_stale_running_entries() == 1
    assert agent.outcome == KILLED and cut_off_notes() == []


def test_unusable_notes_are_skipped() -> None:
    notes = cut_off_sweep.cut_off_notes
    agent = Agent(**WORKING)
    run = agent.note()
    directory = Path(os.environ["SASE_HOME"]) / "axe" / "cut_off_runs"
    (directory / "broken.json").write_text("{")
    (directory / "list.json").write_text("[]")
    (directory / "other.json").write_text(json.dumps({"project_file": "p"}))

    assert notes() == [run]


@pytest.mark.parametrize(
    ("meta", "released"),
    [
        ({"identity": EARLIER_BOOT}, False),
        ({"identity": EARLIER_BOOT, **WORKING}, True),
        (WORKING, False),
        ({"stopped_at": "2026-12-26T12:00:00+00:00", **WORKING}, True),
    ],
    ids=["waited-before-restart", "worked-before-restart", "died-now", "stopped"],
)
def test_agent_list_leaves_cut_off_claims_to_the_sweep(
    meta: dict[str, Any], released: bool
) -> None:
    agent = Agent(**meta)

    assert resolve_running_field_claims([agent.project_file]) == []

    assert agent.claimed != released
    assert agent.outcome is None
