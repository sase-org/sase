"""Inbox notices of the ``epic_liveness`` AXE job for spent recovery attempts.

A recovery attempt that ended while its epic still needs recovery is not
repeated, so the job says so once. Notices go through the real inbox store.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.bead.recovery_submit import (
    OUTCOME_CONSUMED,
    OUTCOME_REPLAYED,
    RecoverySubmission,
)
from sase.core.recovery_facade import (
    RECOVERY_STATE_EXISTING,
    RecoveryActivation,
    RecoveryClaim,
    RecoveryClaimInspect,
)
from sase.notifications.models import Notification
from sase.notifications.store import load_notifications, mark_dismissed
from sase.procs.models import Proc
from sase.scripts import _epic_rearm_notices as notices
from sase.scripts import _epic_recovery_activation as activation_helper
from sase.scripts import sase_chop_epic_liveness as job
from sase.scripts._epic_liveness_state import (
    STATE_FILENAME,
    EpicLivenessCursor,
    read_cursor,
    write_cursor,
)
from tests._epic_liveness_helpers import (
    make_inspection,
    make_report,
    make_row,
    make_runtime,
    make_snapshot,
)

PROJECT = "demo"
EPIC = "demo-epic"
TOKEN = f"{EPIC}.1:evt-1"
PROC_ID = "epic-recovery-0123"
CREATED_AT = "1970-01-01T00:20:00+00:00"
CUTOFF_ISO = "1970-01-01T00:16:40+00:00"
NOW = 5_000.0
KEY = f"recovery-spent:{PROC_ID}:{CREATED_AT}"


def _claim(owner: str = "athena") -> RecoveryClaimInspect:
    return RecoveryClaimInspect(
        claim_key="key",
        project_id=PROJECT,
        epic_id=EPIC,
        close_token=TOKEN,
        state=RECOVERY_STATE_EXISTING,
        claim=RecoveryClaim(
            project_id=PROJECT,
            epic_id=EPIC,
            close_token=TOKEN,
            owner_machine=owner,
            proc_id=PROC_ID,
            request_fingerprint="epic-recovery:0123",
            activation_generation=1,
            created_at=CUTOFF_ISO,
        ),
    )


class _World:
    """One stranded epic, its recovery proc, and repeatable job passes."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.state_dir = tmp_path / "state"
        self.log_path = tmp_path / "recovery.log"
        self.log_path.write_text(
            "Launching\n\x1b[31mError: close token changed\x1b[0m\n\n", encoding="utf-8"
        )
        self.now = NOW
        self.claims: tuple[RecoveryClaimInspect, ...] = (_claim(),)
        self.submission: RecoverySubmission | None = None
        self.proc: Proc | None = Proc(
            proc_id=PROC_ID,
            label=f"Epic recovery · {EPIC}",
            kind="command",
            status="error",
            command=["sase", "bead", "work"],
            cwd="/tmp",
            origin="axe",
            created_at=CREATED_AT,
            log_path=str(self.log_path),
            exit_code=1,
            finished_at="1970-01-01T00:21:00+00:00",
        )
        monkeypatch.setenv("SASE_HOME", str(tmp_path / "home" / ".sase"))
        activation = RecoveryActivation(PROJECT, CUTOFF_ISO, 1)
        monkeypatch.setattr(
            job,
            "enabled_project_store_snapshots",
            lambda: [make_snapshot(PROJECT, tmp_path / PROJECT)],
        )
        monkeypatch.setattr(
            activation_helper,
            "inspect_recovery_store",
            lambda *_args: make_inspection(PROJECT, activation, claims=self.claims),
        )
        monkeypatch.setattr(
            job,
            "load_zombie_report",
            lambda key: make_report(
                key,
                make_row(EPIC, close_at=1_100, close_token=TOKEN),
                generated_at=self.now,
            ),
        )
        monkeypatch.setattr(job, "default_owner_machine", lambda: "athena")
        monkeypatch.setattr(job, "get_proc", lambda _proc_id: self.proc)
        monkeypatch.setattr(job, "submit_recovery_launch", self._submit)
        monkeypatch.setattr(job.time, "time", lambda: self.now)

    def _submit(self, *_args: Any, **_kwargs: Any) -> RecoverySubmission:
        assert self.submission is not None, "this pass must not submit"
        return self.submission

    def run(self) -> tuple[Any, list[str]]:
        runtime = make_runtime(self.state_dir)
        runtime.log.lines = []
        result = job._run(runtime)
        return result, list(runtime.log.lines)

    def cursor(self) -> EpicLivenessCursor:
        return read_cursor(self.state_dir / STATE_FILENAME)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _World:
    return _World(tmp_path, monkeypatch)


def _inbox() -> list[Notification]:
    return load_notifications(include_dismissed=True)


def _count_inbox_reads(monkeypatch: pytest.MonkeyPatch) -> list[bool]:
    reads: list[bool] = []

    def load(include_dismissed: bool = False) -> list[Notification]:
        reads.append(include_dismissed)
        return load_notifications(include_dismissed=include_dismissed)

    monkeypatch.setattr(notices, "load_notifications", load)
    return reads


def test_a_failed_recovery_posts_one_notice_and_later_passes_stay_quiet(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    reads = _count_inbox_reads(monkeypatch)

    first, first_log = world.run()
    second, second_log = world.run()

    (row,) = _inbox()
    assert (row.sender, row.dedup_key) == ("epic_liveness", KEY)
    assert row.notes == [
        f"Epic {EPIC} is still open: its automatic recovery failed",
        f"Recovery proc {PROC_ID} ended error (exit 1) on athena",
        "Last log line: Error: close token changed",
        f"To relaunch it, run: sase bead work {EPIC} --yes-to-all",
    ]
    assert {"epic", "recovery", "failed"} <= set(row.tags)
    assert row.action == "JumpToAgent"
    # No agent is recorded on the proc row, so the jump falls back to the project.
    assert row.action_data["cl_name"] == PROJECT
    assert row.action_data["agent_name"] == f"{EPIC}.land"
    assert first.counters["consumed"] == second.counters["consumed"] == 1
    assert len(first_log) == 1 and "posted a notice" in first_log[0]
    assert second_log == []
    assert reads == [True], "a remembered notice never reads the inbox again"
    assert world.cursor().noticed == [KEY]


def test_a_successful_recovery_that_left_the_epic_open_says_so(world: _World) -> None:
    assert world.proc is not None
    world.log_path.unlink()
    world.proc = replace(world.proc, status="success", exit_code=0, cl_name="my-cl")

    world.run()

    (row,) = _inbox()
    assert row.notes == [
        f"Epic {EPIC} is still open: its automatic recovery ran but did not land it",
        f"Recovery proc {PROC_ID} ended success on athena",
        f"To relaunch it, run: sase bead work {EPIC} --yes-to-all",
    ]
    assert "left-open" in row.tags and "failed" not in row.tags
    assert row.action_data["cl_name"] == "my-cl"


@pytest.mark.parametrize("status", ["pending", "running", "settling"])
def test_an_active_recovery_is_quiet(world: _World, status: str) -> None:
    assert world.proc is not None
    world.proc = replace(world.proc, status=status, finished_at=None)

    result, log = world.run()

    assert result.counters["consumed"] == 1
    assert (_inbox(), log) == ([], [])


def test_a_recovery_that_just_ended_waits_for_the_settlement_grace(
    world: _World,
) -> None:
    """The land agent it launched may not be visible as an owner yet."""
    world.now = 1_260.0 + 119.0
    world.run()
    assert _inbox() == []

    world.now = 1_260.0 + 120.0
    world.run()
    assert len(_inbox()) == 1


@pytest.mark.parametrize(
    ("outcome", "status", "expected"),
    [(OUTCOME_CONSUMED, "error", 1), (OUTCOME_REPLAYED, "running", 0)],
)
def test_the_submission_path_notices_only_a_consumed_attempt(
    world: _World, outcome: str, status: str, expected: int
) -> None:
    """The claim is not in the inspected store yet, so submission finds the proc."""
    assert world.proc is not None
    world.claims = ()
    world.submission = RecoverySubmission(
        outcome=outcome,
        reason=outcome,
        proc_id=PROC_ID,
        proc=replace(world.proc, status=status),
    )

    result, _log = world.run()
    world.run()

    assert result.counters["consumed"] == 1
    assert len(_inbox()) == expected


def test_a_claim_of_another_host_is_left_to_that_host(world: _World) -> None:
    world.claims = (_claim(owner="apollo"),)

    result, _log = world.run()

    assert result.counters["deferred"] == 1
    assert _inbox() == []


def test_a_posting_error_warns_and_is_retried(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_post = job.post_spent_recovery_notice

    def fail(_attempt: object) -> bool:
        raise OSError("inbox is full")

    monkeypatch.setattr(job, "post_spent_recovery_notice", fail)
    result, log = world.run()
    assert result.counters["consumed"] == 1
    assert result.counters["failed"] == 0
    assert len(log) == 1 and "inbox is full" in log[0]
    assert world.cursor().noticed == []

    monkeypatch.setattr(job, "post_spent_recovery_notice", real_post)
    world.run()
    assert len(_inbox()) == 1
    assert world.cursor().noticed == [KEY]


@pytest.mark.parametrize("dismissed", [False, True])
def test_a_crash_before_saving_never_posts_a_second_notice(
    world: _World, dismissed: bool
) -> None:
    world.run()
    (row,) = _inbox()
    if dismissed:
        mark_dismissed(row.id)
    saved = world.cursor()
    write_cursor(
        world.state_dir / STATE_FILENAME,
        EpicLivenessCursor(saved.next_project, saved.candidate_after),
    )

    _result, log = world.run()

    assert [entry.id for entry in _inbox()] == [row.id]
    assert log == []
    assert world.cursor().noticed == [KEY]


def test_a_new_attempt_under_the_same_proc_id_gets_its_own_notice(
    world: _World,
) -> None:
    """Finished rows are pruned by count, and then the same claim can run again."""
    assert world.proc is not None
    world.run()
    later = "1970-01-01T00:50:00+00:00"
    world.proc = replace(world.proc, created_at=later)

    world.run()
    world.run()

    assert sorted(str(row.dedup_key) for row in _inbox()) == sorted(
        [KEY, f"recovery-spent:{PROC_ID}:{later}"]
    )


def test_a_cursor_from_before_notices_loads_with_an_empty_memory(
    tmp_path: Path,
) -> None:
    path = tmp_path / STATE_FILENAME
    old = {
        "schema_version": 1,
        "next_project": "beta",
        "candidate_after": {"alpha": "alpha-1"},
    }
    path.write_text(json.dumps(old), encoding="utf-8")
    assert read_cursor(path) == EpicLivenessCursor("beta", {"alpha": "alpha-1"})

    path.write_text(json.dumps({**old, "noticed": "damaged"}), encoding="utf-8")
    assert read_cursor(path).noticed == []


def test_the_notice_memory_is_bounded_and_keeps_the_newest(tmp_path: Path) -> None:
    cursor = EpicLivenessCursor()
    for index in range(600):
        cursor.remember_notice(f"key-{index}")
    cursor.remember_notice("key-599")
    write_cursor(tmp_path / STATE_FILENAME, cursor)

    noticed = read_cursor(tmp_path / STATE_FILENAME).noticed
    assert (len(noticed), noticed[0], noticed[-1]) == (500, "key-100", "key-599")
