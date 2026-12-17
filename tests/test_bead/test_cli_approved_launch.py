"""``sase bead approved-launch`` CLI tests: verbs, JSON, and refusals."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.bead import cli as bead_cli
from sase.main.parser import create_parser


def _run(argv: list[str]) -> tuple[str, str, int]:
    """Run one ``sase bead approved-launch`` argv, capturing I/O."""
    args = create_parser().parse_args(["bead", *argv])
    assert args.bead_subcommand == "approved-launch"
    out, err, code = io.StringIO(), io.StringIO(), 0
    try:
        with redirect_stdout(out), redirect_stderr(err):
            bead_cli.handle_bead_approved_launch(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    return out.getvalue(), err.getvalue(), code


@pytest.fixture
def _human(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Human shell: isolated journal, no agent markers."""
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    for key in (
        "SASE_AGENT",
        "SASE_AGENT_NAME",
        "SASE_MONITOR_ID",
        "SASE_ARTIFACTS_DIR",
    ):
        monkeypatch.delenv(key, raising=False)


def test_status_empty_journal(_human) -> None:
    out, _, code = _run(["approved-launch", "status"])

    assert code == 0
    assert "Admission: running" in out
    assert "Grants: none" in out


def test_status_json_envelope(_human) -> None:
    out, _, code = _run(["approved-launch", "status", "--json"])

    assert code == 0
    assert json.loads(out)["paused"] is False


def test_dry_run_empty(_human) -> None:
    out, _, code = _run(["approved-launch", "dry-run"])

    assert code == 0
    assert "No grants to evaluate." in out


def test_dry_run_uses_current_day_counts_and_project_labels(
    _human, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import sase.bead.approved_launch as api
    import sase.bead.cli_approved_launch as handler
    import sase.scripts._bead_gate_projects as project_inventory
    import sase.scripts._bead_task_triage_admission as admission
    from sase.bead.model import Issue, IssueType, Status
    from sase.core.rust import require_rust_binding
    from sase.project_display_names import ProjectDisplaySnapshot

    observed_at = int(datetime(2026, 1, 12, 17, 0, tzinfo=UTC).timestamp())
    monkeypatch.setattr(api, "current_time_unix", lambda: observed_at)
    monkeypatch.setattr(
        project_inventory,
        "enabled_project_stores",
        lambda *_args, **_kwargs: [("sase", tmp_path / "beads")],
    )
    monkeypatch.setattr(
        project_inventory,
        "coerce_project_inventory",
        lambda stores: SimpleNamespace(stores=stores),
    )
    bead_ids = [*(f"old-{i}" for i in range(15)), "current"]
    monkeypatch.setattr(
        admission,
        "_list_project_issues",
        lambda _store: [
            Issue(
                id=bead_id, title=bead_id, issue_type=IssueType.TASK, status=Status.OPEN
            )
            for bead_id in bead_ids
        ],
    )
    monkeypatch.setattr(admission, "_live_agent_beads", lambda: {})
    monkeypatch.setattr(admission, "_done_marker_beads", lambda: set())
    monkeypatch.setattr(
        "sase.project_display_names.load_project_display_snapshot",
        lambda: ProjectDisplaySnapshot({"sase": "SASE Project"}),
    )

    reserve = require_rust_binding("approved_launch_reserve")
    for index in range(3):
        request_id = f"prior-{index}"
        bead_id = f"old-{index}"
        prior_at = observed_at - 86400
        api.grant(
            "sase",
            bead_id,
            request_id=request_id,
            generation=1,
            via="bob-tag",
            by="bridge:test",
            granted_at=prior_at,
        )
        reserve(
            str(api.approved_launch_journal_path()),
            "sase",
            request_id,
            bead_id,
            prior_at,
        )
    for index in range(12):
        request_id = f"today-{index}"
        bead_id = f"old-{index + 3}"
        api.grant(
            "sase",
            bead_id,
            request_id=request_id,
            generation=1,
            via="bob-tag",
            by="bridge:test",
            granted_at=observed_at,
        )
        reserve(
            str(api.approved_launch_journal_path()),
            "sase",
            request_id,
            bead_id,
            observed_at,
        )
    api.grant(
        "sase",
        "current",
        request_id="current-request",
        generation=1,
        via="bob-tag",
        by="bridge:test",
        granted_at=observed_at,
    )
    api.report_source("bob-tag", intake="on", unreviewed=0, observed_at=observed_at)

    evaluation_input = admission.collect_dry_run_input(
        [("sase", tmp_path / "beads")], now_unix=observed_at
    )
    expected = api.evaluate(evaluation_input, now_unix=observed_at)
    out, _, code = _run(["approved-launch", "dry-run", "--json"])
    assert code == 0
    assert json.loads(out) == expected
    current = next(row for row in expected if row["request_id"] == "current-request")
    assert current["reason_code"] == "daily_cap"

    out, _, code = _run(["approved-launch", "dry-run"])
    assert code == 0
    assert "hold SASE Project current" in out
    assert "daily cap reached" in out

    status_json, _, json_code = _run(["approved-launch", "status", "--json"])
    status_text, _, text_code = _run(["approved-launch", "status"])
    assert json_code == text_code == 0
    counts = {
        row["day"]: row["count"] for row in json.loads(status_json)["daily_counts"]
    }
    assert sorted(counts.values()) == [3, 12]
    assert "Admitted today: 12" in status_text
    assert "SASE Project" in status_text
    assert json.loads(status_json)["grants"][0]["project"] == "sase"


def test_grant_revoke_pause_resume_round_trip(_human) -> None:
    out, _, code = _run(
        [
            "approved-launch",
            "grant",
            "sase-t1",
            "--project",
            "sase",
            "--request-id",
            "req-1",
            "--generation",
            "1",
            "--via",
            "bob-tag",
            "--by",
            "bridge:test",
        ]
    )
    assert code == 0
    assert "Granted sase-t1 req=req-1" in out

    out, _, code = _run(["approved-launch", "status"])
    assert code == 0
    assert "req=req-1" in out

    out, _, code = _run(["approved-launch", "pause", "holding for the drill"])
    assert code == 0
    assert "paused" in out.lower()

    out, _, code = _run(["approved-launch", "dry-run"])
    assert code == 0
    assert "paused" in out

    out, _, code = _run(["approved-launch", "resume"])
    assert code == 0
    assert "resumed" in out.lower()

    out, _, code = _run(
        ["approved-launch", "revoke", "--project", "sase", "--request-id", "req-1"]
    )
    assert code == 0
    assert "Revoked req=req-1" in out


def test_grant_json_row(_human) -> None:
    out, _, code = _run(
        [
            "approved-launch",
            "grant",
            "sase-t1",
            "--project",
            "sase",
            "--request-id",
            "req-1",
            "--generation",
            "2",
            "--via",
            "bob-tag",
            "--by",
            "bridge:test",
            "--json",
        ]
    )

    assert code == 0
    assert json.loads(out)["generation"] == 2


def test_resolve_without_reservation_exits_1(_human) -> None:
    _, err, code = _run(["approved-launch", "resolve", "sase-t1"])

    assert code == 1
    assert "no open approved-launch reservation" in err


def test_grant_collision_exits_1(_human) -> None:
    argv = [
        "approved-launch",
        "grant",
        "sase-t1",
        "--project",
        "sase",
        "--request-id",
        "req-1",
        "--generation",
        "1",
        "--via",
        "bob-tag",
        "--by",
        "bridge:test",
    ]
    _, _, code = _run(argv)
    assert code == 0
    _, err, code = _run(
        [*argv[:2], "sase-t2", *argv[3:]],
    )

    assert code == 1
    assert "collision" in err


@pytest.mark.parametrize(
    "argv",
    [
        [
            "approved-launch",
            "grant",
            "sase-t1",
            "--project",
            "sase",
            "--request-id",
            "req-1",
            "--generation",
            "1",
            "--via",
            "bob-tag",
        ],
        ["approved-launch", "revoke", "--project", "sase", "--request-id", "req-1"],
        ["approved-launch", "pause", "drill"],
        ["approved-launch", "resume"],
        ["approved-launch", "resolve", "sase-t1"],
    ],
)
def test_writers_refuse_inside_agent_run(
    _human, monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    monkeypatch.setenv("SASE_AGENT_NAME", "agent-under-test")

    _, err, code = _run(argv)

    assert code == 2
    assert "inside an agent run" in err


def test_readers_work_inside_agent_run(_human, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_AGENT_NAME", "agent-under-test")

    _, _, status_code = _run(["approved-launch", "status"])
    _, _, dry_run_code = _run(["approved-launch", "dry-run"])

    assert status_code == 0
    assert dry_run_code == 0


def test_grant_without_project_routes_bead_id(
    _human, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sase.bead.cli_approved_launch as handler

    monkeypatch.setattr(handler, "_route_bead_project", lambda _bead: "sase")
    out, _, code = _run(
        [
            "approved-launch",
            "grant",
            "sase-t1",
            "--request-id",
            "req-1",
            "--generation",
            "1",
            "--via",
            "bob-tag",
            "--by",
            "bridge:test",
        ]
    )

    assert code == 0
    assert "Granted sase-t1 req=req-1" in out
    status_out, _, status_code = _run(["approved-launch", "status", "--json"])
    assert status_code == 0
    (grant_row,) = json.loads(status_out)["grants"]
    assert grant_row["project"] == "sase"


def test_grant_without_project_falls_back_to_cwd(
    _human, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sase.bead.cli_approved_launch as handler

    monkeypatch.setattr(handler, "_route_bead_project", lambda _bead: None)
    monkeypatch.setattr(handler, "_current_project_name", lambda: "cwd-proj")
    out, _, code = _run(
        [
            "approved-launch",
            "grant",
            "sase-t1",
            "--request-id",
            "req-1",
            "--generation",
            "1",
            "--via",
            "bob-tag",
            "--by",
            "bridge:test",
        ]
    )

    assert code == 0
    assert "Granted sase-t1 req=req-1" in out


def test_revoke_without_project_uses_unambiguous_grant(_human) -> None:
    _run(
        [
            "approved-launch",
            "grant",
            "sase-t1",
            "--project",
            "sase",
            "--request-id",
            "req-1",
            "--generation",
            "1",
            "--via",
            "bob-tag",
            "--by",
            "bridge:test",
        ]
    )

    out, _, code = _run(["approved-launch", "revoke", "--request-id", "req-1"])

    assert code == 0
    assert "Revoked req=req-1" in out


def test_revoke_without_project_and_without_grant_exits_1(_human) -> None:
    _, err, code = _run(["approved-launch", "revoke", "--request-id", "req-9"])

    assert code == 1
    assert "no approved-launch grant names request req-9" in err


def test_revoke_without_project_and_ambiguous_grants_exits_1(_human) -> None:
    for project in ("sase", "sase-bob"):
        _run(
            [
                "approved-launch",
                "grant",
                "sase-t1",
                "--project",
                project,
                "--request-id",
                "req-1",
                "--generation",
                "1",
                "--via",
                "bob-tag",
                "--by",
                "bridge:test",
            ]
        )

    _, err, code = _run(["approved-launch", "revoke", "--request-id", "req-1"])

    assert code == 1
    assert "pass --project to choose one" in err


def test_bare_approved_launch_prints_usage(
    _human, capsys: pytest.CaptureFixture[str]
) -> None:
    args = create_parser().parse_args(["bead", "approved-launch"])
    with pytest.raises(SystemExit) as exc:
        bead_cli.handle_bead_approved_launch(args)

    assert exc.value.code == 2
