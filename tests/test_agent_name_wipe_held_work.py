"""Forced reuse saves unfinished work before it gives a workspace away."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from sase.agent.names import _wipe_execute, _wipe_held_work, _wipe_monitors
from sase.agent.names._wipe_attempt import WipeAttempt, recording_wipes
from sase.agent.names._wipe_execute import execute_wipe_plan
from sase.agent.names._wipe_plan import WipePlan
from sase.procs.submission import reconcile_named_procs
from sase.running_field import WorkspaceClaim, get_claimed_workspaces
from sase.workspace_provider.snapshot import restore_git_snapshot
from tests.monitor._fixtures import DEAD_PID, make_starter_agent, write_project_file
from tests.monitor._ghost_fixtures import seed_monitor
from tests.monitor._retention_fixtures import (
    init_retention_repo,
    write_monitor_baselines,
    write_opened_linked,
)

NUMBER = 3


@pytest.fixture(autouse=True)
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.delenv("SASE_AGENT_NAME", raising=False)
    monkeypatch.setattr(_wipe_monitors, "_WAIT_SECONDS", 0.1)
    monkeypatch.setattr(_wipe_held_work, "_EXIT_WAIT_SECONDS", 0.1)


@dataclass
class Turn:
    """A turn that is over and still holds workspace #3."""

    path: Path
    checkout: Path
    project_file: str
    attempt: WipeAttempt

    def wipe(self, *others: Path) -> Any:
        plan = WipePlan("acme", artifact_dirs={self.path, *others}, names={"acme"})
        with recording_wipes(self.attempt):
            return execute_wipe_plan(plan)

    def amend(self, **fields: Any) -> None:
        meta = self.path / "agent_meta.json"
        meta.write_text(json.dumps({**json.loads(meta.read_text()), **fields}))

    @property
    def claims(self) -> list[WorkspaceClaim]:
        return get_claimed_workspaces(self.project_file)

    def refused(self, reason: str, *others: Path) -> None:
        """Wipe, and expect *reason*, blamed on this turn, with nothing lost."""
        before = self.claims
        result = self.wipe(*others)
        assert reason in "; ".join(result.errors)
        assert {failure.artifacts_dir for failure in result.failures} == {
            str(self.path)
        }
        assert self.path.exists() and not result.artifact_dirs_removed
        assert self.claims == before
        assert self.attempt.can_repeat

    def break_repo(self, repo: Path | None = None) -> None:
        head = (repo or self.checkout) / ".git" / "HEAD"
        head.rename(head.with_name("HEAD.away"))


type MakeTurn = Callable[..., Turn]


@pytest.fixture(name="monitor")
def monitor_factory(tmp_path: Path) -> MakeTurn:
    def make(*, dirty: bool = True, pinned: bool = True, pid: int = DEAD_PID) -> Turn:
        path = seed_monitor(tmp_path)
        reconcile_named_procs()
        checkout = init_retention_repo(tmp_path / "work" / "repo", dirty=dirty)
        turn = Turn(path, checkout, "", WipeAttempt())
        turn.amend(workspace_num=NUMBER, workspace_dir=str(checkout), pid=DEAD_PID)
        turn.project_file = _claim(path, "ace-monitor", pid=pid, pinned=pinned)
        return turn

    return make


@pytest.fixture(name="agent")
def agent_factory(tmp_path: Path) -> MakeTurn:
    def make(*, pinned: bool = False, meta: bool = True) -> Turn:
        checkout = init_retention_repo(tmp_path / "work" / "repo", dirty=True)
        path = Path(
            make_starter_agent(
                "proj",
                "20260906120000",
                "acme",
                pid=DEAD_PID,
                run_started_at="2026-09-06T12:00:00Z",
                workspace_num=NUMBER,
                workspace_dir=str(checkout),
            )
        )
        (path / "done.json").write_text(json.dumps({"outcome": "failed"}))
        write_monitor_baselines(str(path), [("primary", checkout)])
        if not meta:
            (path / "agent_meta.json").unlink()
        project_file = _claim(path, "ace(run)", pid=DEAD_PID, pinned=pinned)
        return Turn(path, checkout, project_file, WipeAttempt())

    return make


def _claim(path: Path, workflow: str, *, pid: int, pinned: bool) -> str:
    claim = WorkspaceClaim(
        NUMBER, workflow, "acme", pid, artifacts_timestamp=path.name, pinned=pinned
    )
    return write_project_file("proj", running_claims=[claim])


# --- Saving -------------------------------------------------------------------


@pytest.mark.parametrize("pinned", [True, False])
def test_unfinished_work_is_saved_and_the_workspace_freed(
    monitor: MakeTurn, tmp_path: Path, pinned: bool
) -> None:
    turn = monitor(pinned=pinned)
    result = turn.wipe()
    assert not result.errors
    assert not turn.path.exists() and turn.claims == []
    [saved] = turn.attempt.saved
    assert (saved.agent_name, saved.workspace_num, saved.partial) == (
        "acme--mon",
        NUMBER,
        False,
    )
    assert saved.repo == str(turn.checkout)
    restore_git_snapshot(saved.manifest, tmp_path / "restored")
    restored = tmp_path / "restored" / "tracked.txt"
    assert restored.read_text() == "session owned\n"
    # Saving only reads. Whoever gets the workspace next cleans it.
    assert (turn.checkout / "tracked.txt").read_text() == "session owned\n"


def test_an_ordinary_agent_is_saved_too(agent: MakeTurn) -> None:
    turn = agent(pinned=True)
    assert not turn.wipe().errors
    assert len(turn.attempt.saved) == 1 and turn.claims == []


def test_a_clean_workspace_needs_no_snapshot(monitor: MakeTurn) -> None:
    turn = monitor(dirty=False)
    assert not turn.wipe().errors
    assert turn.attempt.saved == [] and turn.claims == []


def test_a_checkout_that_is_gone_has_nothing_to_save(monitor: MakeTurn) -> None:
    turn = monitor()
    shutil.rmtree(turn.checkout)
    assert not turn.wipe().errors
    assert turn.attempt.saved == [] and turn.claims == []


def test_a_checkout_on_a_missing_disk_is_not_gone(monitor: MakeTurn) -> None:
    turn = monitor()
    turn.checkout.parent.rename(turn.checkout.parent.with_name("unmounted"))
    turn.refused("the checkout is missing")


def test_a_repository_inside_the_checkout_is_saved_as_well(monitor: MakeTurn) -> None:
    turn = monitor()
    nested = init_retention_repo(
        turn.checkout / "sase" / "repos" / "linked" / "core", dirty=True
    )
    (turn.checkout / ".git" / "info" / "exclude").write_text("sase/repos/\n")
    assert not turn.wipe().errors
    assert {saved.repo for saved in turn.attempt.saved} == {
        str(turn.checkout),
        str(nested),
    }


# --- A save that fails --------------------------------------------------------


@pytest.mark.parametrize("pinned", [True, False])
def test_a_monitor_that_cannot_be_saved_keeps_everything(
    monitor: MakeTurn, tmp_path: Path, pinned: bool
) -> None:
    turn = monitor(pinned=pinned)
    turn.break_repo()
    ordinary = tmp_path / "ordinary"
    ordinary.mkdir()
    result = turn.wipe(ordinary)
    [failure] = result.failures
    assert failure.name == "acme--mon"
    assert failure.reason.startswith(
        "workspace #3 holds unfinished work of acme--mon that could not be saved: "
    )
    assert turn.path.exists() and ordinary.exists()
    [claim] = turn.claims
    assert claim.pinned


def test_an_ordinary_agent_that_cannot_be_saved_gives_its_workspace_back(
    agent: MakeTurn, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = agent()

    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError("no space left on device")

    monkeypatch.setattr(
        "sase.workspace_provider.repo_snapshot.refresh_repo_snapshot", full
    )
    assert not turn.wipe().errors
    assert turn.claims == [] and turn.attempt.saved == []
    [warning] = turn.attempt.warnings
    assert "stays in workspace #3" in warning and "no space left" in warning


def test_work_outside_of_the_checkout_keeps_an_ordinary_agent(
    agent: MakeTurn, tmp_path: Path
) -> None:
    turn = agent()
    outside = init_retention_repo(tmp_path / "elsewhere", dirty=True)
    write_opened_linked(str(turn.path), "elsewhere", outside)
    turn.break_repo(outside)
    result = turn.wipe()
    assert str(outside) in "; ".join(result.errors)
    assert turn.path.exists()
    [claim] = turn.claims
    assert claim.pinned
    # What could be saved is known, and that it is not everything.
    [saved] = turn.attempt.saved
    assert saved.repo == str(turn.checkout) and saved.partial


@pytest.mark.parametrize(
    "name", ["finalizer_baseline.json", "opened_linked_workspaces.json"]
)
def test_a_broken_list_of_repositories_is_never_an_empty_one(
    monitor: MakeTurn, name: str
) -> None:
    turn = monitor()
    (turn.path / name).write_text("{", encoding="utf-8")
    turn.refused(name)


@pytest.mark.parametrize("starter_lists", [True, False])
def test_a_monitor_can_rely_on_its_starters_list(
    monitor: MakeTurn, starter_lists: bool
) -> None:
    turn = monitor()
    starter = make_starter_agent(
        "proj", "20260906115900", "acme--0", workspace_num=NUMBER
    )
    if starter_lists:
        write_monitor_baselines(starter, [("primary", turn.checkout)])
    turn.amend(
        run_started_at="2026-09-06T12:00:00Z", monitor_starter_artifacts_dir=starter
    )
    if starter_lists:
        assert not turn.wipe(Path(starter)).errors
    else:
        turn.refused("finalizer_baseline.json")


# --- A second attempt ---------------------------------------------------------


def _refuse(*_args: object) -> None:
    raise ValueError("late refusal")


def _fail_after_saving(turn: Turn, monkeypatch: pytest.MonkeyPatch) -> str:
    """Let a wipe save the work and then stop. Return the snapshot."""
    with monkeypatch.context() as patched:
        patched.setattr(_wipe_monitors, "verify_monitors", _refuse)
        assert turn.wipe().errors
    [saved] = turn.attempt.saved
    assert turn.claims and turn.path.exists()
    return saved.manifest


def test_a_second_attempt_uses_the_same_snapshot(
    monitor: MakeTurn, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = monitor()
    first = _fail_after_saving(turn, monkeypatch)
    assert not turn.wipe().errors
    assert [saved.manifest for saved in turn.attempt.saved] == [first]


@pytest.mark.parametrize("change", ["pack", "files"])
def test_a_second_attempt_saves_again_what_is_not_safe(
    monitor: MakeTurn, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, change: str
) -> None:
    turn = monitor()
    first = _fail_after_saving(turn, monkeypatch)
    if change == "pack":
        pack = Path(first).with_name("snapshot.pack")
        pack.write_bytes(pack.read_bytes()[:-30] + b"\0" * 30)
    else:
        (turn.checkout / "tracked.txt").write_text("later\n")
    turn.attempt = WipeAttempt()
    assert not turn.wipe().errors
    [saved] = turn.attempt.saved
    assert saved.manifest != first
    restore_git_snapshot(saved.manifest, tmp_path / "restored")
    expected = "later\n" if change == "files" else "session owned\n"
    assert (tmp_path / "restored" / "tracked.txt").read_text() == expected


# --- What must still refuse ---------------------------------------------------


def test_hijack_custody_refuses(agent: MakeTurn) -> None:
    from tests.test_bead._hijack_hold_helpers import hold_agent

    turn = agent(pinned=True)
    hold_agent(turn.path, "acme")
    turn.refused("under hijack custody")
    assert turn.attempt.saved == []


def test_an_open_gate_refuses(agent: MakeTurn, monkeypatch: pytest.MonkeyPatch) -> None:
    turn = agent(pinned=True)
    gate = Path(
        make_starter_agent(
            "proj",
            "20260906120100",
            "acme--gate",
            agent_session="acme",
            agent_session_role="gate",
            turn_kind="gate",
            gate_id="gate-1",
            gate_kind="epic_plan",
            gate_state="pending",
            parent_timestamp=turn.path.name,
        )
    )
    turn.refused("its gate still needs workspace #3", gate)


def test_a_monitor_reserved_for_recovery_refuses(monitor: MakeTurn) -> None:
    turn = monitor()
    turn.amend(monitor_after_restart="recovery")
    turn.refused("reserved for the agent that starts after the restart")


def test_an_agent_that_comes_back_by_itself_refuses(
    agent: MakeTurn, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = agent()
    (turn.path / "done.json").unlink()
    monkeypatch.setattr(
        "sase.reboot.claims.RestartClaims.owner", lambda *_args: "restart"
    )
    turn.refused("comes back by itself")


def test_an_interrupted_command_that_may_still_run_refuses(
    monitor: MakeTurn, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = monitor()
    monkeypatch.setattr(
        "sase.monitor_interrupt.unconfirmed_stop_error",
        lambda _meta: "the interrupted command may still run",
    )
    turn.refused("the interrupted command may still run")


def test_a_cancel_that_still_saves_refuses(agent: MakeTurn) -> None:
    from sase.agent.bead_stop.saved_work import saving
    from sase.turns.stop_hold import claim_owner, end_stop_hold, place_stop_hold

    turn = agent()
    with saving(turn.path):
        turn.refused("a cancel is still saving its work")
    owner = claim_owner(turn.project_file, turn.claims[0])
    assert owner is not None and place_stop_hold(owner, str(turn.path)) is None
    turn.refused("a cancel is still saving its work")
    end_stop_hold(owner)
    assert not turn.wipe().errors


@pytest.fixture(name="child")
def live_child() -> Iterator[subprocess.Popen[bytes]]:
    process = subprocess.Popen(["sleep", "300"], start_new_session=True)
    yield process
    process.kill()
    process.wait()


def test_a_child_that_outlived_its_monitor_refuses(
    monitor: MakeTurn,
    child: subprocess.Popen[bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turn = monitor()
    monkeypatch.setattr(
        "sase.monitor.leftovers.leftover_pids", lambda *_args: (child.pid,)
    )
    turn.refused(f"it can still write to workspace #3 (PID {child.pid})")
    assert turn.attempt.saved == [] and child.poll() is None


def test_a_joined_run_that_may_still_go_on_refuses(monitor: MakeTurn) -> None:
    turn = monitor()
    turn.amend(monitor_tool_run_id="run-1", monitor_tool_run_joined=True)
    turn.refused("tool run run-1 may still be running")


def test_a_follow_up_agent_outside_of_the_plan_refuses(monitor: MakeTurn) -> None:
    turn = monitor()
    turn.amend(monitor_followup_outcome="launched", monitor_followup_agent="acme--1")
    turn.refused("successor outside the wipe plan")


def test_a_monitor_claim_of_another_process_refuses(monitor: MakeTurn) -> None:
    turn = monitor(pid=DEAD_PID - 1)
    turn.refused("no verified monitor owns its claim on workspace #3")


@pytest.mark.parametrize("both", [True, False])
def test_a_monitor_claim_without_markers_refuses(monitor: MakeTurn, both: bool) -> None:
    turn = monitor()
    (turn.path / "agent_meta.json").unlink()
    if both:
        (turn.path / "done.json").unlink()
        turn.refused("no verified monitor owns its claim on workspace #3")
    else:
        turn.refused("its metadata is gone")


def test_a_pinned_agent_without_metadata_refuses(agent: MakeTurn) -> None:
    turn = agent(pinned=True, meta=False)
    turn.refused("its metadata is gone")


def test_unreadable_claims_stop_the_whole_batch(
    agent: MakeTurn, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = agent()

    def unreadable(*_args: object) -> None:
        raise OSError("permission denied")

    monkeypatch.setattr(
        "sase.agent.bead_stop.turn_facts.ProjectMarkers.__init__", unreadable
    )
    result = turn.wipe()
    assert "claims of project proj could not be read" in result.errors[0]
    assert result.failures == () and turn.path.exists()


def test_a_new_occupant_keeps_the_workspace(
    agent: MakeTurn, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = agent()
    real = _wipe_execute._stop_and_save

    def hand_over(*args: Any) -> None:
        real(*args)
        write_project_file(
            "proj",
            running_claims=[
                WorkspaceClaim(NUMBER, "ace(run)", "next", 1, "20260906130000")
            ],
        )

    monkeypatch.setattr(_wipe_execute, "_stop_and_save", hand_over)
    assert not turn.wipe().errors
    [claim] = turn.claims
    assert (claim.cl_name, claim.pinned) == ("next", False)
    assert turn.attempt.released == []


# --- Who is told --------------------------------------------------------------


@pytest.mark.parametrize("fails_later", [False, True])
def test_a_relaunch_from_the_tui_notifies(
    monitor: MakeTurn, monkeypatch: pytest.MonkeyPatch, fails_later: bool
) -> None:
    from sase.agent.launch_validation import wipe_names_for_forced_reuse
    from sase.agent.names import ForcedReuseCleanupError, rebuild_name_registry
    from sase.notifications import load_notifications

    turn = monitor()
    rebuild_name_registry()
    if fails_later:
        monkeypatch.setattr(_wipe_monitors, "verify_monitors", _refuse)
        with pytest.raises(ForcedReuseCleanupError, match="late refusal"):
            wipe_names_for_forced_reuse(["acme--mon"])
    else:
        wipe_names_for_forced_reuse(["acme--mon"])
    assert turn.path.exists() is fails_later
    [notification] = [
        item for item in load_notifications() if item.sender == "workspace-rescue"
    ]
    assert "acme--mon" in "\n".join(notification.notes)
