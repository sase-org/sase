"""Approved-launch Python API tests: journal ops and agent refusal."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.bead import approved_launch as api


@pytest.fixture
def _home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Isolate the journal and clear agent markers."""
    home = tmp_path / "sase-home"
    home.mkdir()
    monkeypatch.setenv("SASE_HOME", str(home))
    for key in (
        "SASE_AGENT",
        "SASE_AGENT_NAME",
        "SASE_MONITOR_ID",
        "SASE_ARTIFACTS_DIR",
    ):
        monkeypatch.delenv(key, raising=False)
    return home


def _grant(**overrides) -> dict:
    values = {
        "project": "sase",
        "bead_id": "sase-t1",
        "request_id": "req-1",
        "generation": 1,
        "via": "bob-tag",
        "by": "bridge:bob_sase",
    }
    values.update(overrides)
    project = values.pop("project")
    bead_id = values.pop("bead_id")
    return api.grant(project, bead_id, **values)


def test_grant_is_idempotent_on_exact_retry(_home: Path) -> None:
    first = _grant()
    second = _grant()
    assert first == second
    assert api.status()["grants"] == [first]


def test_grant_succeeds_when_the_doorbell_cannot_be_touched(
    _home: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (_home / "approved_launch.doorbell").symlink_to(_home / "missing" / "bell")

    row = _grant()

    assert row["state"] == "granted"
    assert api.status()["grants"] == [row]
    assert "could not wake approved-launch admission" in caplog.text


def test_grant_rings_beside_the_journal_it_wrote(_home: Path, tmp_path: Path) -> None:
    _grant(journal_path=tmp_path / "other" / "journal.sqlite")

    assert (tmp_path / "other" / "approved_launch.doorbell").exists()
    assert not (_home / "approved_launch.doorbell").exists()


def test_grant_collision_on_different_bead(_home: Path) -> None:
    _grant()
    with pytest.raises(Exception, match="collision"):
        _grant(bead_id="sase-t2")
    with pytest.raises(Exception, match="collision"):
        _grant(generation=2)


def test_revoke_and_unknown_revoke(_home: Path) -> None:
    row = _grant()
    revoked = api.revoke("sase", "req-1")
    assert revoked["state"] == "revoked"
    assert revoked["bead_id"] == row["bead_id"]
    with pytest.raises(Exception, match="[Nn]ot found"):
        api.revoke("sase", "req-missing")


def test_report_source_upserts_latest(_home: Path) -> None:
    first = api.report_source("bob-tag", intake="on", unreviewed=2)
    assert first["intake"] == "on"
    second = api.report_source("bob-tag", intake="tripped", unreviewed=9)
    assert second["intake"] == "tripped"
    assert api.status()["source_reports"] == [second]


def test_report_source_rejects_bad_intake(_home: Path) -> None:
    with pytest.raises(ValueError, match="intake"):
        api.report_source("bob-tag", intake="maybe", unreviewed=0)


def test_pause_and_resume_round_trip(_home: Path) -> None:
    assert api.status()["paused"] is False
    api.pause("holding for the drill")
    assert api.status()["paused"] is True
    api.resume()
    assert api.status()["paused"] is False


def test_resolve_marks_launched_or_releases(_home: Path) -> None:
    _grant()
    journal = api.approved_launch_journal_path()
    from sase.core.rust import require_rust_binding

    require_rust_binding("approved_launch_reserve")(
        str(journal), "sase", "req-1", "sase-t1", api.current_time_unix()
    )
    launched = api.resolve("sase-t1", launched=True)
    assert launched["state"] == "launched"
    assert api.reservation("sase", "req-1")["state"] == "launched"


def test_resolve_releases_without_proof(_home: Path) -> None:
    _grant()
    journal = api.approved_launch_journal_path()
    from sase.core.rust import require_rust_binding

    require_rust_binding("approved_launch_reserve")(
        str(journal), "sase", "req-1", "sase-t1", api.current_time_unix()
    )
    released = api.resolve("sase-t1", launched=False)
    assert released["state"] == "released"


def test_resolve_without_reservation_is_lookup_error(_home: Path) -> None:
    _grant()
    with pytest.raises(LookupError, match="no open approved-launch reservation"):
        api.resolve("sase-t1", launched=True)


def test_new_york_day_rolls_over_at_midnight() -> None:
    # 04:59 UTC is still the prior day in New York; 05:00 starts the new one.
    assert api._new_york_day(1797310740) == "2026-12-14"
    assert api._new_york_day(1797310800) == "2026-12-15"


@pytest.mark.parametrize(
    "writer",
    [
        lambda: api.grant(
            "sase",
            "sase-t1",
            request_id="req-9",
            generation=1,
            via="bob-tag",
            by="human:tester",
        ),
        lambda: api.revoke("sase", "req-9"),
        lambda: api.report_source("bob-tag", intake="on", unreviewed=0),
        lambda: api.pause("drill"),
        lambda: api.resume(),
        lambda: api.resolve("sase-t1", launched=False),
    ],
)
def test_every_writer_refuses_inside_agent_run(
    _home: Path, monkeypatch: pytest.MonkeyPatch, writer
) -> None:
    monkeypatch.setenv("SASE_AGENT_NAME", "agent-under-test")
    with pytest.raises(api.ApprovedLaunchRefusal, match="inside an agent run"):
        writer()


def test_writers_fail_closed_when_identity_unreadable(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom() -> bool:
        raise RuntimeError("identity store exploded")

    monkeypatch.setattr(api, "agent_marker_present", _boom)
    with pytest.raises(api.ApprovedLaunchRefusal, match="inside an agent run"):
        api.grant(
            "sase",
            "sase-t1",
            request_id="req-9",
            generation=1,
            via="bob-tag",
            by="human:tester",
        )


def test_grant_stamps_human_caller_without_by(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(api, "_human_caller_name", lambda: "tester")
    row = api.grant("sase", "sase-t1", request_id="req-1", generation=1, via="bob-tag")
    assert row["by"] == "human:tester"


def test_grant_refuses_unreadable_human_caller(
    _home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    import sase.agent.identity as identity

    monkeypatch.setattr(
        identity, "resolve_audit_identity", lambda *a, **k: SimpleNamespace(name="")
    )
    with pytest.raises(api.ApprovedLaunchRefusal, match="caller identity"):
        api.grant("sase", "sase-t1", request_id="req-1", generation=1, via="bob-tag")
    monkeypatch.setattr(
        identity,
        "resolve_audit_identity",
        lambda *a, **k: SimpleNamespace(name="unknown"),
    )
    with pytest.raises(api.ApprovedLaunchRefusal, match="caller identity"):
        api.grant("sase", "sase-t2", request_id="req-2", generation=1, via="bob-tag")


def _make_launch_proc(
    *,
    proc_id: str = "proc-1",
    status: str = "running",
    project: str | None = "sase",
    command: list[str] | None = None,
    tags: list[str] | None = None,
) -> object:
    from sase.procs.models import Proc

    return Proc(
        proc_id=proc_id,
        label="Task launch · sase-t1",
        kind="command",
        status=status,
        command=command
        if command is not None
        else ["sase", "bead", "work", "sase-t1", "--yes-to-all"],
        cwd="/tmp/leased",
        origin="api",
        created_at="2026-12-19T13:24:41Z",
        log_path="/tmp/procs/proc-1.log",
        project=project,
        tags=tags if tags is not None else ["task", "launch"],
    )


@pytest.mark.parametrize("status", ["pending", "running", "settling"])
def test_launch_proc_status_returns_active_for_matching_active_proc(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    proc = _make_launch_proc(status=status)
    monkeypatch.setattr(
        "sase.procs.get_proc", lambda proc_id: proc if proc_id == "proc-1" else None
    )

    assert api.launch_proc_status("sase", "sase-t1", "proc-1") == "active"


@pytest.mark.parametrize("status", ["success", "error", "killed"])
def test_launch_proc_status_returns_finished_for_matching_terminal_proc(
    monkeypatch: pytest.MonkeyPatch, status: str
) -> None:
    proc = _make_launch_proc(status=status)
    monkeypatch.setattr("sase.procs.get_proc", lambda _proc_id: proc)

    assert api.launch_proc_status("sase", "sase-t1", "proc-1") == "finished"


def test_launch_proc_status_rejects_cross_project_and_bead_collisions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proc = _make_launch_proc(project="other-proj")
    monkeypatch.setattr("sase.procs.get_proc", lambda _proc_id: proc)

    assert api.launch_proc_status("sase", "sase-t1", "proc-1") == "missing"

    wrong_bead = _make_launch_proc(
        command=["sase", "bead", "work", "sase-t10", "--yes-to-all"]
    )
    monkeypatch.setattr("sase.procs.get_proc", lambda _proc_id: wrong_bead)

    assert api.launch_proc_status("sase", "sase-t1", "proc-1") == "missing"


def test_launch_proc_status_rejects_unrelated_commands_missing_tags_and_stale_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sase.procs.get_proc", lambda _proc_id: None)
    assert api.launch_proc_status("sase", "sase-t1", "stale-proc") == "missing"
    assert api.launch_proc_status("sase", "sase-t1", "") == "missing"

    unrelated = _make_launch_proc(command=["sase", "agent", "run", "sase-t1"])
    monkeypatch.setattr("sase.procs.get_proc", lambda _proc_id: unrelated)
    assert api.launch_proc_status("sase", "sase-t1", "proc-1") == "missing"

    untagged = _make_launch_proc(tags=["launch"])
    monkeypatch.setattr("sase.procs.get_proc", lambda _proc_id: untagged)
    assert api.launch_proc_status("sase", "sase-t1", "proc-1") == "missing"

    mismatched_id = _make_launch_proc(proc_id="proc-other")
    monkeypatch.setattr("sase.procs.get_proc", lambda _proc_id: mismatched_id)
    assert api.launch_proc_status("sase", "sase-t1", "proc-1") == "missing"


def test_launch_proc_status_returns_unavailable_on_store_failure_or_bad_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(_proc_id: str) -> object:
        raise RuntimeError("/secret/path/procs.json: lock timed out")

    monkeypatch.setattr("sase.procs.get_proc", _boom)
    assert api.launch_proc_status("sase", "sase-t1", "proc-1") == "unavailable"

    weird = _make_launch_proc(status="corrupt")
    monkeypatch.setattr("sase.procs.get_proc", lambda _proc_id: weird)
    assert api.launch_proc_status("sase", "sase-t1", "proc-1") == "unavailable"


def test_launch_proc_status_reads_real_proc_store(_home: Path) -> None:
    from sase.procs import append_proc, update_proc

    append_proc(
        _make_launch_proc(proc_id="proc-live", status="running", project="sase")
    )
    append_proc(
        _make_launch_proc(proc_id="proc-other", status="running", project="other")
    )

    assert api.launch_proc_status("sase", "sase-t1", "proc-live") == "active"
    assert api.launch_proc_status("other", "sase-t1", "proc-live") == "missing"
    assert api.launch_proc_status("sase", "sase-t1", "proc-other") == "missing"
    assert api.launch_proc_status("sase", "sase-t1", "proc-absent") == "missing"

    update_proc("proc-live", status="error", exit_code=1)
    assert api.launch_proc_status("sase", "sase-t1", "proc-live") == "finished"
