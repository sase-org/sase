"""``sase bead approved-launch`` CLI tests: verbs, JSON, and refusals."""

from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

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
