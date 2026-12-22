"""Submission outcomes, notices, report mode, and bounds of ``epic_rearm``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.axe.chop_script_context import ChopScriptContext, write_chop_context
from sase.bead.model import IssueType
from sase.bead.project import BeadProject
from sase.bead.recovery_submit import OUTCOME_ABORTED, OUTCOME_CONSUMED
from sase.chops.builtin import run_builtin_chop
from sase.core.epic_rearm_facade import EpicRearmReport, EpicRearmVerdict
from sase.notification_gates.durability import file_lock
from sase.scripts import _epic_rearm_evaluate as rearm_evaluate
from sase.scripts import _epic_rearm_outcomes as rearm_outcomes
from sase.scripts import sase_chop_epic_rearm as job
from sase.scripts._epic_rearm_pass import RearmPass
from sase.scripts._epic_rearm_state import STATE_FILENAME, read_state, write_state
from tests._axe_chop_wait_checks_helpers import (
    make_reboot_killed_epic_waiters,
    seed_rearm_epic,
)
from tests._epic_rearm_job_helpers import (
    FakeLaunches,
    arm_and_run,
    install_launches,
    proc_id,
    rearm_notices,
    run_pass,
)
from tests.test_bead._epic_rearm_helpers import BOOT_NOW, write_slot


def _dedup_keys() -> list[str]:
    return sorted(row.dedup_key or "" for row in rearm_notices())


def test_crash_between_submitting_and_noticing_posts_the_notice_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic, _phase_dir, _land_dir = make_reboot_killed_epic_waiters(tmp_path, monkeypatch)
    launches = install_launches(monkeypatch)
    real_post = rearm_outcomes.post_rearm_notice

    def crash(*_args: object, **_kwargs: object) -> bool:
        raise RuntimeError("notification store unavailable")

    monkeypatch.setattr(rearm_outcomes, "post_rearm_notice", crash)
    state_dir = tmp_path / "state"
    submitted = arm_and_run(state_dir)
    assert submitted.counters["submitted"] == 1
    assert rearm_notices() == []

    monkeypatch.setattr(rearm_outcomes, "post_rearm_notice", real_post)
    noticed = run_pass(state_dir)
    quiet = run_pass(state_dir)

    assert launches.calls == [(epic.project, epic.epic_id, BOOT_NOW)]
    assert noticed.counters["notices"] == 1
    assert quiet.counters["notices"] == 0
    assert _dedup_keys() == [f"rearm:{epic.project}:{epic.epic_id}:{BOOT_NOW}"]


def test_lost_state_after_a_notice_replays_the_claim_without_a_second_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_reboot_killed_epic_waiters(tmp_path, monkeypatch)
    launches = install_launches(monkeypatch, FakeLaunches(outcomes=["submitted"]))
    state_dir = tmp_path / "state"
    assert arm_and_run(state_dir).counters["submitted"] == 1

    # Lose everything but the cutoff, as if the pass died before saving it.
    state_path = state_dir / STATE_FILENAME
    state = read_state(state_path)
    state.settled.clear()
    state.notified.clear()
    write_state(state_path, state)
    launches.outcomes.append(OUTCOME_CONSUMED)
    replayed = run_pass(state_dir)

    assert len(launches.calls) == 2
    assert replayed.counters["consumed"] == 1
    assert replayed.counters["submitted"] == 0
    assert len(rearm_notices()) == 1
    assert run_pass(state_dir).counters["settled"] == 1
    assert len(launches.calls) == 2


def test_failed_submission_posts_one_failure_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic, _phase_dir, _land_dir = make_reboot_killed_epic_waiters(tmp_path, monkeypatch)
    launches = install_launches(
        monkeypatch,
        FakeLaunches(outcomes=[OUTCOME_ABORTED], reasons=["proc_lookup_failed"]),
    )
    state_dir = tmp_path / "state"

    failed = arm_and_run(state_dir)
    repeat = run_pass(state_dir)

    assert failed.counters["failed"] == 1
    assert failed.status == "check_error"
    assert repeat.counters["failed"] == 0
    assert len(launches.calls) == 1
    (notice,) = rearm_notices()
    assert notice.dedup_key == f"rearm-failed:{epic.project}:{epic.epic_id}:{BOOT_NOW}"
    notes = "\n".join(notice.notes)
    assert "proc_lookup_failed" in notes
    assert f"sase bead work {epic.epic_id} --yes-to-all" in notes


def test_guard_refusals_defer_and_the_tenth_posts_one_failure_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_reboot_killed_epic_waiters(tmp_path, monkeypatch)
    refusals = 11
    launches = install_launches(
        monkeypatch,
        FakeLaunches(
            outcomes=[OUTCOME_ABORTED] * refusals,
            reasons=["guard_refused:a live owner appeared"] * refusals,
        ),
    )
    state_dir = tmp_path / "state"
    assert run_pass(state_dir).reason == "cutoff_armed"

    results = [run_pass(state_dir) for _ in range(refusals)]

    assert len(launches.calls) == refusals
    assert all(result.counters["deferred"] == 1 for result in results)
    assert all(result.counters["failed"] == 0 for result in results)
    assert [result.counters["notices"] for result in results] == [0] * 9 + [1, 0]
    (notice,) = rearm_notices()
    assert "10 consecutive passes deferred" in "\n".join(notice.notes)


def test_claimed_proc_that_failed_while_still_eligible_posts_one_notice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic, _phase_dir, _land_dir = make_reboot_killed_epic_waiters(tmp_path, monkeypatch)
    launches = install_launches(monkeypatch)
    state_dir = tmp_path / "state"
    assert arm_and_run(state_dir).counters["submitted"] == 1
    launches.procs[proc_id(epic.epic_id)] = "running"
    assert run_pass(state_dir).counters["settled"] == 1

    launches.procs[proc_id(epic.epic_id)] = "error"
    failed = run_pass(state_dir)
    repeat = run_pass(state_dir)

    assert len(launches.calls) == 1
    assert failed.counters["failed"] == 1
    assert repeat.counters["failed"] == 0
    assert repeat.counters["settled"] == 1
    assert _dedup_keys() == [
        f"rearm-failed:{epic.project}:{epic.epic_id}:{BOOT_NOW}",
        f"rearm:{epic.project}:{epic.epic_id}:{BOOT_NOW}",
    ]


def test_newly_armed_activation_makes_submissions_wait_one_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_reboot_killed_epic_waiters(tmp_path, monkeypatch)
    launches = install_launches(monkeypatch, activation=(None, True, None))
    state_dir = tmp_path / "state"

    waiting = arm_and_run(state_dir)
    assert waiting.counters["deferred"] == 1
    assert launches.calls == []

    install_launches(monkeypatch, launches)
    assert run_pass(state_dir).counters["submitted"] == 1


def test_at_most_three_submissions_per_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = seed_rearm_epic(tmp_path, monkeypatch)
    epic_ids = [first.epic_id]
    with BeadProject(first.repo) as project:
        for index in range(3):
            epic = project.create(f"Epic {index}", IssueType.PLAN)
            project.create("P1", IssueType.PHASE, parent_id=epic.id)
            epic_ids.append(epic.id)
    for epic_id in epic_ids:
        write_slot(first.home, f"{epic_id}.land", epic_id=epic_id)
    launches = install_launches(monkeypatch)
    state_dir = tmp_path / "state"

    capped = arm_and_run(state_dir)
    rest = run_pass(state_dir)

    assert capped.counters["eligible"] == 4
    assert capped.counters["submitted"] == 3
    assert capped.counters["deferred"] == 1
    assert rest.counters["submitted"] == 1
    assert sorted(call[1] for call in launches.calls) == sorted(epic_ids)


def test_projects_cut_off_by_the_budget_go_first_on_the_next_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic = seed_rearm_epic(tmp_path, monkeypatch)
    for project in ("alpha", "beta"):
        write_slot(epic.home, epic.land_name, epic_id=epic.epic_id, project=project)
    install_launches(monkeypatch)
    order: list[str] = []
    expired = {"now": False}

    def evaluate(project: str, epic_ids: list[str], **_kwargs: object) -> object:
        order.append(project)
        expired["now"] = True
        verdict = EpicRearmVerdict(
            project_id=project, epic_id=epic_ids[0], reason="zombie_deferred"
        )
        return EpicRearmReport(verdicts=(verdict,))

    monkeypatch.setattr(rearm_evaluate, "evaluate_rearm", evaluate)
    monkeypatch.setattr(RearmPass, "out_of_time", lambda _self: expired["now"])
    state_dir = tmp_path / "state"
    assert run_pass(state_dir).reason == "cutoff_armed"

    for _ in range(3):
        expired["now"] = False
        result = run_pass(state_dir)
        assert result.reason == "budget_exhausted"
        assert result.counters["deferred"] == 1

    assert order == ["alpha", "beta", "alpha"]


def test_malformed_state_rearms_the_cutoff_and_launches_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_reboot_killed_epic_waiters(tmp_path, monkeypatch)
    launches = install_launches(monkeypatch)
    state_dir = tmp_path / "state"
    state_dir.mkdir()
    (state_dir / STATE_FILENAME).write_text('{"schema_version": 1}', encoding="utf-8")

    result = run_pass(state_dir)

    assert result.reason == "cutoff_armed"
    assert launches.calls == []
    assert read_state(state_dir / STATE_FILENAME).armed


def _write_dry_run_context(tmp_path: Path) -> Path:
    path = tmp_path / "context.json"
    write_chop_context(
        ChopScriptContext(
            max_hook_runners=1,
            max_agent_runners=1,
            zombie_timeout_seconds=60,
            query="",
            lumberjack_name="waits",
            state_dir=str(tmp_path / "state"),
            all_patches_file="",
            filtered_patches_file="",
            result_file=str(tmp_path / "result.json"),
            dry_run=True,
        ),
        str(path),
    )
    return path


def test_report_mode_writes_nothing_and_prints_the_counts(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    make_reboot_killed_epic_waiters(tmp_path, monkeypatch)
    launches = install_launches(monkeypatch)
    state_dir = tmp_path / "state"
    context = _write_dry_run_context(tmp_path)

    run_builtin_chop(job.CHOP_NAME, ["--context", str(context)])
    unarmed = capsys.readouterr().out
    assert "armed=false" in unarmed
    assert "epic_pre_cutoff=1" in unarmed
    assert "would_submit=0" in unarmed
    assert not (state_dir / STATE_FILENAME).exists()

    assert run_pass(state_dir).reason == "cutoff_armed"
    state_before = (state_dir / STATE_FILENAME).read_bytes()
    capsys.readouterr()
    run_builtin_chop(job.CHOP_NAME, ["--context", str(context)])
    report = capsys.readouterr().out
    result = json.loads((tmp_path / "result.json").read_text(encoding="utf-8"))

    assert "armed=true" in report
    assert "would_submit=1" in report
    assert "submitted=0" in report
    assert "epic_eligible=1" in report
    assert result["counters"]["would_submit"] == 1
    assert launches.calls == []
    assert rearm_notices() == []
    assert (state_dir / STATE_FILENAME).read_bytes() == state_before


def test_contended_lock_returns_already_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_reboot_killed_epic_waiters(tmp_path, monkeypatch)
    launches = install_launches(monkeypatch)
    state_dir = tmp_path / "state"
    state_dir.mkdir()

    with file_lock(state_dir / "epic_rearm.lock", timeout=0.0):
        result = run_pass(state_dir)

    assert result.reason == "already_running"
    assert launches.calls == []
    assert not (state_dir / STATE_FILENAME).exists()
