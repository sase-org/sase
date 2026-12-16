"""Incremental wait_checks / bead_claim_checks scan short-circuits and parity."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import sase.scripts.sase_chop_bead_claim_checks as claim_checks
import sase.scripts._chop_wait_checks_run as wait_checks_run
import sase.scripts._chop_wait_checks_run_fs as wait_checks_fs
import sase.scripts._chop_wait_checks_run_waiters as wait_checks_waiters
from sase.core.agent_scan_facade import (
    default_agent_artifact_index_path,
    rebuild_agent_artifact_index,
)
from sase.core.process_identity import process_identity_token
from sase.notifications.store import load_notifications
from sase.scripts._chop_bead_claim_scan import BEAD_CLAIM_RECONCILED_MARKER
from sase.scripts._chop_incremental_index import chop_scan_full_walk
from tests._agent_names_fixtures import DEAD_PID, make_agent
from tests._axe_chop_bead_claim_checks_helpers import make_runtime
from tests._axe_chop_wait_checks_helpers import (
    make_reboot_killed_epic_waiters,
    make_waiting_agent,
    run_wait_checks,
)
from tests._epic_rearm_job_helpers import (
    install_launches,
    rearm_notices,
    run_pass,
)

FULL_WALK_ENV = "SASE_CHOP_SCAN_FULL_WALK"


def _count_wait_meta_reads(
    monkeypatch: pytest.MonkeyPatch,
) -> list[int]:
    original = wait_checks_fs.read_json_dict
    reads = [0]

    def counting_read_json_dict(path: Path) -> dict[str, Any] | None:
        if path.name == "agent_meta.json":
            reads[0] += 1
        return original(path)

    monkeypatch.setattr(
        wait_checks_fs,
        "read_json_dict",
        counting_read_json_dict,
    )
    return reads


def _rebuild_test_index(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    index_path = default_agent_artifact_index_path()
    rebuild_agent_artifact_index(index_path, tmp_path / ".sase" / "projects")
    return index_path


def _write_claim_artifact(
    tmp_path: Path,
    *,
    timestamp: str,
    name: str,
    bead_id: str,
    promoted: bool,
    tombstoned: bool = False,
) -> Path:
    artifact_dir = (
        tmp_path / ".sase" / "projects" / "sase" / "artifacts" / "ace-run" / timestamp
    )
    artifact_dir.mkdir(parents=True)
    (artifact_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": name,
                "bead_id": bead_id,
                "bead_claim_promoted": promoted,
                "pid": 123,
            }
        ),
        encoding="utf-8",
    )
    if tombstoned:
        (artifact_dir / BEAD_CLAIM_RECONCILED_MARKER).write_text(
            "{}\n", encoding="utf-8"
        )
    return artifact_dir


def test_chop_scan_full_walk_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(FULL_WALK_ENV, raising=False)
    assert chop_scan_full_walk() is False
    monkeypatch.setenv(FULL_WALK_ENV, "1")
    assert chop_scan_full_walk() is True
    monkeypatch.setenv(FULL_WALK_ENV, "false")
    assert chop_scan_full_walk() is False


def test_wait_checks_skip_path_does_not_read_agent_meta(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    make_agent(
        tmp_path,
        "proj",
        "20260506010101",
        "idle-agent",
        done=True,
        outcome="completed",
    )
    reads = _count_wait_meta_reads(monkeypatch)

    run_wait_checks(tmp_path, monkeypatch)

    assert reads[0] == 0


def test_wait_checks_already_ready_does_not_read_agent_meta(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waiter = make_waiting_agent(tmp_path, "foo")
    (waiter / "ready.json").write_text("{}\n", encoding="utf-8")
    make_agent(
        tmp_path,
        "proj",
        "20260506010101",
        "foo",
        done=True,
        outcome="completed",
    )
    reads = _count_wait_meta_reads(monkeypatch)

    run_wait_checks(tmp_path, monkeypatch)

    assert reads[0] == 0
    assert (waiter / "ready.json").exists()


def test_wait_checks_filesystem_view_resolves_live_waiter(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    waiter = make_waiting_agent(tmp_path, "foo")
    make_agent(
        tmp_path,
        "proj",
        "20260506010101",
        "foo",
        done=True,
        outcome="completed",
    )

    run_wait_checks(tmp_path, monkeypatch)
    out = capsys.readouterr().out

    assert json.loads((waiter / "ready.json").read_text(encoding="utf-8")) == {
        "resolved_deps": ["foo"],
        "released_by": "wait_checks",
    }
    assert "ready_written=1" in out
    # The fixture waiter writes no agent_meta.json, so it classifies as
    # unknown liveness and resolves as if live.
    assert "live_waiting=0" in out
    assert "dead_waiting=0" in out
    assert "unknown_liveness=1" in out


def _write_waiter_meta(waiter: Path, meta: dict) -> None:
    (waiter / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")


def test_wait_checks_only_dead_pending_skips_dependency_view(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    waiter = make_waiting_agent(tmp_path, "foo")
    _write_waiter_meta(waiter, {"name": "dead-waiter", "pid": DEAD_PID})
    make_agent(
        tmp_path,
        "proj",
        "20260506010101",
        "foo",
        done=True,
        outcome="completed",
    )
    reads = _count_wait_meta_reads(monkeypatch)

    def _fail_rows(*_args: object, **_kwargs: object) -> None:
        pytest.fail("dead-only tick must not build a dependency view")

    monkeypatch.setattr(wait_checks_run, "filesystem_dependency_rows", _fail_rows)
    monkeypatch.setattr(wait_checks_waiters, "filesystem_dependency_rows", _fail_rows)

    run_wait_checks(tmp_path, monkeypatch)
    out = capsys.readouterr().out

    # Only the dead waiter's own meta is read, for classification.
    assert reads[0] == 1
    assert not (waiter / "ready.json").exists()
    assert "dead_waiting=1" in out
    assert "live_waiting=0" in out
    assert "reason=no_live_waiters" in out


def test_wait_checks_dead_waiter_with_satisfied_dep_stays_parked(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waiter = make_waiting_agent(tmp_path, "foo")
    _write_waiter_meta(waiter, {"name": "dead-waiter", "pid": DEAD_PID})
    make_agent(
        tmp_path,
        "proj",
        "20260506010101",
        "foo",
        done=True,
        outcome="completed",
    )

    run_wait_checks(tmp_path, monkeypatch)

    assert not (waiter / "ready.json").exists()


def test_wait_checks_pid_reuse_counts_as_dead(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    waiter = make_waiting_agent(tmp_path, "foo")
    # A live pid with a mismatched process_identity is a reused pid: the
    # original runner is gone.
    _write_waiter_meta(
        waiter,
        {"name": "reused-pid", "pid": os.getpid(), "process_identity": "0:0"},
    )
    make_agent(
        tmp_path,
        "proj",
        "20260506010101",
        "foo",
        done=True,
        outcome="completed",
    )

    run_wait_checks(tmp_path, monkeypatch)
    out = capsys.readouterr().out

    assert not (waiter / "ready.json").exists()
    assert "dead_waiting=1" in out
    assert "reason=no_live_waiters" in out


def test_reboot_killed_epic_waiters_are_counted_then_rearmed_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    epic, phase_dir, land_dir = make_reboot_killed_epic_waiters(tmp_path, monkeypatch)

    run_wait_checks(tmp_path, monkeypatch)
    out = capsys.readouterr().out

    # wait_checks only counts the reboot-killed waiters: no release, no notice.
    assert "dead_waiting=2" in out
    assert not (phase_dir / "ready.json").exists()
    assert not (land_dir / "ready.json").exists()
    assert load_notifications() == []

    launches = install_launches(monkeypatch)
    state_dir = tmp_path / "state"
    armed = run_pass(state_dir)
    assert armed.reason == "cutoff_armed"
    assert launches.calls == []

    rearmed = run_pass(state_dir)
    assert launches.calls == [(epic.project, epic.epic_id, "boot-now")]
    assert rearmed.counters["submitted"] == 1
    assert rearmed.counters["dead_previous_boot"] == 2
    (notice,) = rearm_notices()
    assert f"{epic.phase_id}, {epic.land_name}" in " ".join(notice.notes)

    repeat = run_pass(state_dir)
    assert len(launches.calls) == 1
    assert repeat.counters["submitted"] == 0
    assert len(rearm_notices()) == 1


def test_wait_checks_live_pid_waiter_still_resolves(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    waiter = make_waiting_agent(tmp_path, "foo")
    _write_waiter_meta(
        waiter,
        {
            "name": "live-waiter",
            "pid": os.getpid(),
            "process_identity": process_identity_token(os.getpid()),
        },
    )
    make_agent(
        tmp_path,
        "proj",
        "20260506010101",
        "foo",
        done=True,
        outcome="completed",
    )

    run_wait_checks(tmp_path, monkeypatch)
    out = capsys.readouterr().out

    assert json.loads((waiter / "ready.json").read_text(encoding="utf-8")) == {
        "resolved_deps": ["foo"],
        "released_by": "wait_checks",
    }
    assert "live_waiting=1" in out
    assert "dead_waiting=0" in out


def test_wait_checks_dead_waiter_with_terminal_blocker_notifies_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waiter = make_waiting_agent(tmp_path, "wf")
    _write_waiter_meta(waiter, {"name": "dead-waiter", "pid": DEAD_PID})
    make_agent(
        tmp_path,
        "proj",
        "20260506010101",
        "wf.1",
        workflow_name="wf",
        done=True,
        outcome="failed",
    )

    run_wait_checks(tmp_path, monkeypatch)

    assert not (waiter / "ready.json").exists()
    assert load_notifications() == []


def test_bead_claim_index_prepass_skips_full_scan_when_idle(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    _write_claim_artifact(
        tmp_path,
        timestamp="20260724120000",
        name="sase-1.1",
        bead_id="sase-1.1",
        promoted=True,
    )
    _rebuild_test_index(tmp_path, monkeypatch)

    monkeypatch.setattr(
        claim_checks,
        "scan_agent_artifacts",
        lambda *_args, **_kwargs: pytest.fail(
            "idle index prepass must not scan_agent_artifacts"
        ),
    )
    monkeypatch.setattr(
        claim_checks,
        "_process_project_claims",
        lambda *_args, **_kwargs: pytest.fail("idle index prepass opened a bead store"),
    )

    result = claim_checks._run(make_runtime(tmp_path))

    assert result.reason == "no_claim_reconciliation_candidates"


def test_bead_claim_tombstoned_owner_is_skipped_by_index_prepass(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    _write_claim_artifact(
        tmp_path,
        timestamp="20260724120000",
        name="sase-1.1",
        bead_id="sase-1.1",
        promoted=False,
        tombstoned=True,
    )
    _rebuild_test_index(tmp_path, monkeypatch)
    monkeypatch.setattr(
        claim_checks,
        "scan_agent_artifacts",
        lambda *_args, **_kwargs: pytest.fail(
            "tombstoned index prepass must not scan_agent_artifacts"
        ),
    )

    result = claim_checks._run(make_runtime(tmp_path))

    assert result.reason == "no_claim_reconciliation_candidates"


def test_bead_claim_full_walk_still_scans_when_index_exists(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    _write_claim_artifact(
        tmp_path,
        timestamp="20260724120000",
        name="sase-1.1",
        bead_id="sase-1.1",
        promoted=True,
    )
    _rebuild_test_index(tmp_path, monkeypatch)
    monkeypatch.setenv(FULL_WALK_ENV, "1")
    scanned: list[Path] = []

    def tracking_scan(root: Path, _options: object) -> SimpleNamespace:
        scanned.append(root)
        return SimpleNamespace(records=[])

    monkeypatch.setattr(claim_checks, "scan_agent_artifacts", tracking_scan)

    result = claim_checks._run(make_runtime(tmp_path))

    assert scanned
    assert result.reason == "no_claim_reconciliation_candidates"
