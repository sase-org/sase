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
        str(journal), "sase", "req-1", "sase-t1", api._now_unix()
    )
    launched = api.resolve("sase-t1", launched=True)
    assert launched["state"] == "launched"
    assert api.reservation("sase", "req-1")["state"] == "launched"


def test_resolve_releases_without_proof(_home: Path) -> None:
    _grant()
    journal = api.approved_launch_journal_path()
    from sase.core.rust import require_rust_binding

    require_rust_binding("approved_launch_reserve")(
        str(journal), "sase", "req-1", "sase-t1", api._now_unix()
    )
    released = api.resolve("sase-t1", launched=False)
    assert released["state"] == "released"


def test_resolve_without_reservation_is_lookup_error(_home: Path) -> None:
    _grant()
    with pytest.raises(LookupError, match="no open approved-launch reservation"):
        api.resolve("sase-t1", launched=True)


def test_dry_run_holds_unknown_bead(_home: Path) -> None:
    _grant()
    api.report_source("bob-tag", intake="on", unreviewed=0)
    decisions = api.dry_run(project_beads=[])
    assert len(decisions) == 1
    assert decisions[0]["verdict"] == "hold"
    assert decisions[0]["reason_text"] == "bead unavailable"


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
