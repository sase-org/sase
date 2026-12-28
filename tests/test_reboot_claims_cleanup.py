"""No cleanup takes the workspace or the bead of an agent that comes back.

Every cleanup runs for real against real claims, turns and restart records. Only
the boots, the clock and the bead store are the test's.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.ace.scheduler import stale_running_sweep
from sase.ace.scheduler._stale_running_cut_off import settle_noted_runs
from sase.ace.scheduler.orphan_cleanup import cleanup_orphaned_workspace_claims
from sase.ace.scheduler.stale_running_cleanup import cleanup_stale_running_entries
from sase.ace.tui.models._loaders import _running_loaders
from sase.agent._user_kill_intent import write_user_kill_intent
from sase.agent.cut_off import CutOffRun, cut_off_notes, save_cut_off_note
from sase.core.paths import sase_projects_dir
from sase.core.process_identity import process_identity_token
from sase.reboot.claims import RestartClaims
from sase.running_field import (
    WorkspaceClaim,
    get_claimed_workspaces,
    hold_workspace_claim,
    transfer_workspace_claim,
)
from sase.scripts import sase_chop_bead_claim_checks as claim_checks
from tests._axe_chop_bead_claim_checks_helpers import (
    install_leased_apply,
    make_claimed_issue,
    make_runtime,
)
from tests._reboot_helpers import (
    PROJECT,
    Agents,
    Machine,
    change_json,
    project_file_of,
)

#: No process has these PIDs, whatever the machine is doing.
DEAD_PID = 2**22 + 7
OTHER_DEAD_PID = 2**22 + 9


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Machine:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    machine = Machine(monkeypatch)
    machine.restart("a")
    machine.now += 3600
    return machine


@pytest.fixture
def agents(machine: Machine, tmp_path: Path) -> Agents:
    return Agents(machine, tmp_path)


def _claims() -> dict[str, WorkspaceClaim]:
    """Return the claims that are left, by the turn that they were made for."""
    project_file = sase_projects_dir() / PROJECT / f"{PROJECT}.sase"
    return {
        str(claim.artifacts_timestamp): claim
        for claim in get_claimed_workspaces(str(project_file))
    }


def _claimed(*turns: Path) -> list[bool]:
    left = _claims()
    return [turn.name in left for turn in turns]


def _launch(directory: Path, name: str) -> dict[str, Any]:
    return {"event": name, "key": str(directory), "launch_id": "launch-1"}


# --- Workspaces -------------------------------------------------------------


def test_the_sweep_frees_nobody_before_the_search_is_done(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting", pid=DEAD_PID)
    # These two wait without a workspace of their own, on the same shared slot.
    shared = agents.waiting("shared", workspace=0, pid=DEAD_PID)
    legacy = agents.waiting("legacy", workspace=0, pid=DEAD_PID, saved_start=False)
    working = agents.working("working", workspace=13, pid=DEAD_PID)
    silent = agents.waiting("silent", workspace=14, pid=DEAD_PID)
    for file in silent.iterdir():
        file.unlink()
    agents.touch(silent)
    everybody = (waiting, shared, legacy, working, silent)

    machine.boot("b")
    assert cleanup_stale_running_entries() == 0
    machine.store.observe_boot()
    assert cleanup_stale_running_entries() == 0
    machine.scan(seconds=0)
    assert cleanup_stale_running_entries() == 0
    assert _claimed(*everybody) == [True] * 5

    assert machine.scan().complete
    # Working turns stay protected until the hijack ledger takes custody.
    assert cleanup_stale_running_entries() == 2
    assert _claimed(*everybody) == [True, True, False, True, False]
    assert _claims()[shared.name].workspace_num == 0


def test_the_claim_of_a_launch_under_way_stays_with_its_new_process(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting", pid=DEAD_PID)
    machine.boot("b")
    machine.scan()
    machine.advance(_launch(waiting, "agent_starting"))
    # The new process got the claim and died before it wrote to the turn.
    (claim,) = _claims().values()
    assert transfer_workspace_claim(
        str(project_file_of(waiting)),
        claim.workspace_num,
        from_pid=DEAD_PID,
        to_pid=OTHER_DEAD_PID,
        new_workflow=claim.workflow,
        new_artifacts_timestamp=claim.artifacts_timestamp,
        expected_from=claim,
    ).success

    assert cleanup_stale_running_entries() == 0
    assert _claims()[waiting.name].pid == OTHER_DEAD_PID


def test_a_crash_after_the_return_is_cleaned_up_as_always(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting", pid=DEAD_PID)
    machine.boot("b")
    machine.scan()
    machine.advance(_launch(waiting, "agent_starting"))
    change_json(
        waiting / "agent_meta.json", lambda meta: meta.update(process_identity="b:9")
    )
    machine.advance(_launch(waiting, "agent_back"), {"event": "settled"})

    assert cleanup_stale_running_entries() == 1
    done = json.loads((waiting / "done.json").read_text(encoding="utf-8"))
    assert (done["outcome"], done["kill_source"]) == ("killed", "external")


def test_a_stop_by_a_person_frees_the_claim_at_once(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting", pid=DEAD_PID)
    machine.boot("b")
    write_user_kill_intent(waiting, pid=DEAD_PID, source="test")

    assert cleanup_stale_running_entries() == 1


def test_a_pinned_claim_stays_and_stays_pinned(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting", pid=DEAD_PID)
    (claim,) = _claims().values()
    assert hold_workspace_claim(
        str(project_file_of(waiting)),
        claim.workspace_num,
        claim.workflow,
        str(claim.cl_name),
        str(claim.artifacts_timestamp),
    ).success
    machine.boot("b")

    assert cleanup_stale_running_entries() == 0
    machine.scan()
    assert cleanup_stale_running_entries() == 0
    assert _claims()[waiting.name].pinned


@pytest.mark.parametrize(("days_up", "released"), [(1, 0), (400, 1)])
def test_a_claim_is_held_from_the_restart_and_not_forever(
    machine: Machine,
    agents: Agents,
    monkeypatch: pytest.MonkeyPatch,
    days_up: int,
    released: int,
) -> None:
    agents.waiting("waiting", pid=DEAD_PID)
    machine.boot("b")
    booted_at = datetime.now(UTC) - timedelta(days=days_up)
    monkeypatch.setattr(stale_running_sweep, "current_boot_time_utc", lambda: booted_at)
    # It had been waiting for longer than any claim may be held.
    monkeypatch.setattr(stale_running_sweep, "_held_claim_exceeds_ttl", lambda *_: True)

    assert cleanup_stale_running_entries() == released


def test_a_noted_run_gets_no_result_before_the_search_saw_it(
    machine: Machine, agents: Agents
) -> None:
    working = agents.working("working", pid=DEAD_PID)
    note = CutOffRun(
        project_file=str(project_file_of(working)),
        artifacts_dir=str(working),
        turn_dir=str(working),
        pid=DEAD_PID,
        process_identity="a:1001",
        signalled_at=machine.now,
    )
    assert save_cut_off_note(note)
    machine.boot("b")

    cleanup_stale_running_entries()
    assert not (working / "done.json").exists() and cut_off_notes() == [note]

    machine.scan()
    # This fixture has no Git repository. Even a failed save keeps the claim.
    assert machine.outcomes() == {"working": ("held", "work_not_saved")}
    marker = json.loads((working / "done.json").read_text())
    assert (
        marker["recovery"]["hijack_id"]
        == machine.rows()["working"]["hold"]["hijack_id"]
    )
    cleanup_stale_running_entries()
    assert json.loads((working / "done.json").read_text()) == marker
    assert _claims()[working.name].pinned and cut_off_notes() == []


def test_the_note_about_the_old_process_does_not_end_the_returned_agent(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting", pid=DEAD_PID)
    note = CutOffRun(
        project_file=str(project_file_of(waiting)),
        artifacts_dir=str(waiting),
        turn_dir=str(waiting),
        pid=DEAD_PID,
        process_identity="a:1001",
        signalled_at=machine.now,
    )
    assert save_cut_off_note(note)
    machine.boot("b")
    machine.scan()
    machine.advance(_launch(waiting, "agent_starting"), _launch(waiting, "agent_back"))
    # It is back, its wait is over, and it works.
    me = os.getpid()
    change_json(
        waiting / "agent_meta.json",
        lambda meta: meta.update(
            pid=me, process_identity=process_identity_token(me), run_started_at="now"
        ),
    )

    settle_noted_runs(RestartClaims())

    assert not (waiting / "done.json").exists() and cut_off_notes() == []


def test_a_reverted_patch_does_not_free_the_claim(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting", pid=DEAD_PID)
    legacy = agents.waiting("legacy", workspace=13, pid=DEAD_PID, saved_start=False)
    patch: Any = SimpleNamespace(
        name=PROJECT, status="Reverted", file_path=str(project_file_of(waiting))
    )
    machine.boot("b")
    assert cleanup_orphaned_workspace_claims([patch]) == 0

    machine.scan()
    assert cleanup_orphaned_workspace_claims([patch]) == 1
    assert _claimed(waiting, legacy) == [True, False]


def test_the_agent_list_frees_no_claim_of_a_returning_agent(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting", pid=DEAD_PID)
    legacy = agents.waiting("legacy", workspace=13, pid=DEAD_PID, saved_start=False)
    files = [str(project_file_of(waiting))]
    machine.boot("b")
    _running_loaders.resolve_running_field_claims(files)
    assert _claimed(waiting, legacy) == [True, True]

    machine.scan()
    _running_loaders.resolve_running_field_claims(files)
    assert _claimed(waiting, legacy) == [True, False]


def test_the_agent_list_frees_no_claim_that_changed_hands(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting", pid=DEAD_PID)
    (seen,) = _claims().values()
    assert transfer_workspace_claim(
        str(project_file_of(waiting)),
        seen.workspace_num,
        from_pid=DEAD_PID,
        to_pid=OTHER_DEAD_PID,
        new_workflow=seen.workflow,
        new_artifacts_timestamp=seen.artifacts_timestamp,
    ).success

    _running_loaders._release_stale_running_claim(str(project_file_of(waiting)), seen)

    assert _claims()[waiting.name].pid == OTHER_DEAD_PID


# --- Beads ------------------------------------------------------------------


@pytest.fixture
def bead_project(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> MagicMock:
    """A bead store where "waiting" and "legacy" each claimed their own bead."""
    monkeypatch.setenv("SASE_CHOP_SCAN_FULL_WALK", "1")
    claimed = {
        f"{name}-bead": make_claimed_issue(bead_id=f"{name}-bead", assignee=name)
        for name in ("waiting", "legacy")
    }
    project = MagicMock()
    project.release_agent_claim.side_effect = lambda bead, _agent: (
        claimed.pop(bead),
        True,
    )
    install_leased_apply(monkeypatch, tmp_path, project=project)
    monkeypatch.setattr(
        claim_checks, "_read_claimed_issues", lambda _dir: list(claimed.values())
    )
    return project


def _tombstones(*turns: Path) -> list[bool]:
    return [(d / claim_checks.BEAD_CLAIM_RECONCILED_MARKER).exists() for d in turns]


def test_a_returning_agent_keeps_its_bead(
    machine: Machine, agents: Agents, bead_project: MagicMock, tmp_path: Path
) -> None:
    waiting, legacy = (
        agents.waiting(
            name,
            workspace=None,
            pid=DEAD_PID,
            saved_start=name == "waiting",
            bead_id=f"{name}-bead",
            bead_claim_promoted=False,
        )
        for name in ("waiting", "legacy")
    )
    machine.boot("b")
    claim_checks._run(make_runtime(tmp_path))
    bead_project.release_agent_claim.assert_not_called()
    assert _tombstones(waiting, legacy) == [False, False]

    # The other agent's bead is free, and the same store read shows both.
    machine.scan()
    claim_checks._run(make_runtime(tmp_path))
    bead_project.release_agent_claim.assert_called_once_with("legacy-bead", "legacy")
    assert _tombstones(waiting, legacy) == [False, True]

    write_user_kill_intent(waiting, pid=DEAD_PID, source="test")
    claim_checks._run(make_runtime(tmp_path))
    assert bead_project.release_agent_claim.call_args.args == (
        "waiting-bead",
        "waiting",
    )
    assert _tombstones(waiting, legacy) == [True, True]


def test_a_restart_that_is_noticed_late_leaves_no_tombstone(
    machine: Machine,
    agents: Agents,
    bead_project: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    waiting = agents.waiting(
        "waiting",
        workspace=None,
        pid=DEAD_PID,
        bead_id="waiting-bead",
        bead_claim_promoted=False,
    )
    machine.boot("b")
    answers = iter([False])
    real = claim_checks._may_come_back
    monkeypatch.setattr(
        claim_checks, "_may_come_back", lambda record: next(answers, real(record))
    )

    claim_checks._run(make_runtime(tmp_path))

    bead_project.release_agent_claim.assert_not_called()
    assert _tombstones(waiting) == [False]
