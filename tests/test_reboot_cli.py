"""Inspect saved restarts without advancing them. Resume only exact local holds."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest

from sase.agent.hijack import ledger
from sase.core.machine_restart_facade import judge_restart_hold
from sase.core.process_identity import process_identity_token
from sase.main._dispatch_remaining import dispatch_remaining_commands
from sase.main.parser import create_parser
from sase.main.reboot_handler import handle_reboot_command
from sase.reboot import pause, successor
from sase.reboot._pause_stop import hold_observation
from sase.reboot.facts import read_claims, turn_of_process
from sase.reboot.readiness import Readiness
from sase.reboot.records import read_turn_records
from sase.reboot.returns import ReturnResult
from sase.reboot.store import RebootStore
from tests._reboot_helpers import Agents, Machine, change_json
from tests.test_reboot_successor import Paused
from tests.workspace_provider.test_rescue._helpers import init_repo, redirect_state


def _run(*args: str) -> int:
    parsed = create_parser(only="reboot").parse_args(["reboot", *args])
    return handle_reboot_command(parsed)


def _status(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    assert _run("status", "--json") == 0
    return json.loads(capsys.readouterr().out)


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paused:
    paused = Paused(tmp_path, monkeypatch)
    paused.pause()
    monkeypatch.setattr(successor, "RecoveryDeps", paused.txn.deps)
    return paused


def test_reboot_help_and_subcommand_help(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(RebootStore, "read", lambda self: pytest.fail("read"))
    for full in (False, True):
        parser = create_parser(only=None if full else "reboot")
        with pytest.raises(SystemExit) as done:
            parser.parse_args(["reboot", "--help"])
        assert done.value.code == 0
        help_text = capsys.readouterr().out
        for expected in (
            "-n",
            "--dry-run",
            "-w",
            "--wait",
            "-y",
            "--yes",
            "resume",
            "status",
            "130",
        ):
            assert expected in help_text
    with pytest.raises(SystemExit) as resume_help:
        _run("resume", "-h")
    assert resume_help.value.code == 0
    resume_text = capsys.readouterr().out
    assert "NAME" in resume_text and "--all" in resume_text
    with pytest.raises(SystemExit) as status_help:
        _run("status", "-h")
    assert status_help.value.code == 0
    assert "--json" in capsys.readouterr().out


@pytest.mark.parametrize("full", [False, True])
def test_reboot_full_and_lazy_parsing(full: bool) -> None:
    parser = create_parser(only=None if full else "reboot")

    bare = parser.parse_args(["reboot"])
    assert bare.command == "reboot" and bare.reboot_subcommand is None
    assert bare.dry_run is False and bare.wait is None and bare.yes is False

    flagged = parser.parse_args(["reboot", "-n", "-w", "30m", "-y"])
    assert flagged.reboot_subcommand is None
    assert flagged.dry_run is True and flagged.wait == "30m" and flagged.yes is True

    long_flagged = parser.parse_args(["reboot", "--dry-run", "--wait", "90s", "--yes"])
    assert long_flagged.dry_run is True
    assert long_flagged.wait == "90s"
    assert long_flagged.yes is True

    status_args = parser.parse_args(["reboot", "status", "-j"])
    assert status_args.reboot_subcommand == "status" and status_args.json is True

    resume_args = parser.parse_args(["reboot", "resume", "acme--1"])
    assert resume_args.reboot_subcommand == "resume" and resume_args.name == "acme--1"

    resume_all = parser.parse_args(["reboot", "resume", "-a"])
    assert resume_all.reboot_subcommand == "resume" and resume_all.all is True

    # Long-option abbreviation is disabled on the reboot action.
    for abbrev in (["--dry"], ["--dry-r"], ["--wa", "5m"], ["--ye"]):
        with pytest.raises(SystemExit) as bad:
            parser.parse_args(["reboot", *abbrev])
        assert bad.value.code == 2


@pytest.mark.parametrize("full", [False, True])
@pytest.mark.parametrize(
    "args",
    [
        ["-n", "status"],
        ["-y", "status"],
        ["-w", "5m", "status"],
        ["-n", "-y", "status"],
        ["-n", "resume", "-a"],
        ["-y", "resume", "-a"],
        ["-w", "5m", "resume", "acme--1"],
        ["status", "-n"],
        ["status", "-y"],
        ["status", "-w", "5m"],
        ["resume", "-a", "-y"],
        ["resume", "-a", "-w", "5m"],
    ],
)
def test_action_flags_cannot_mix_with_subcommands(full: bool, args: list[str]) -> None:
    parser = create_parser(only=None if full else "reboot")
    with pytest.raises(SystemExit) as bad:
        handle_reboot_command(parser.parse_args(["reboot", *args]))
    assert bad.value.code == 2


@pytest.mark.parametrize(
    "raw",
    [
        "",
        "0",
        "0s",
        "-5s",
        "abc",
        "30d",
        "nan",
        "inf",
        "1e400",
        "9" * 400,
        "9" * 308 + "h",
    ],
)
@pytest.mark.parametrize("extra", [[], ["-n"], ["-n", "-y"]])
def test_invalid_or_nonfinite_wait_is_rejected(raw: str, extra: list[str]) -> None:
    parser = create_parser(only="reboot")
    with pytest.raises(SystemExit) as bad:
        handle_reboot_command(parser.parse_args(["reboot", *extra, "--wait", raw]))
    assert bad.value.code == 2


def test_bare_reboot_dispatches_through_remaining_dispatcher(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.main import reboot_handler

    called: list[tuple[bool, bool, str | None]] = []

    def fake_handle(args: Any) -> int:
        called.append((args.dry_run, args.yes, args.wait))
        return 130

    monkeypatch.setattr(reboot_handler, "handle_reboot_command", fake_handle)
    parser = create_parser()
    with pytest.raises(SystemExit) as done:
        dispatch_remaining_commands(parser.parse_args(["reboot", "-w", "5m", "-y"]))
    assert done.value.code == 130
    assert called == [(False, True, "5m")]


@pytest.mark.parametrize(
    "args", [[], ["--all", "a"], ["a", "-a"], ["a", "b"], ["--al"]]
)
def test_resume_requires_exactly_one_target(args: list[str]) -> None:
    with pytest.raises(SystemExit) as invalid:
        _run("resume", *args)
    assert invalid.value.code == 2


def test_no_history_and_damaged_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    redirect_state(tmp_path, monkeypatch)
    machine = Machine(monkeypatch)
    assert _status(capsys)["status"] == "no_history"
    assert not machine.store.path.exists()
    machine.restart("a")
    assert _run("status") == 0
    assert "No restart recorded" in capsys.readouterr().out
    machine.store.path.write_text('{"prompt":"private"')
    assert _run("status", "-j") == 1
    output = capsys.readouterr().out
    assert json.loads(output)["status"] == "error" and "private" not in output
    assert _run("resume", "--all") == 1


def test_waiters_and_agents_without_custody_are_visible_but_never_resumed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    redirect_state(tmp_path, monkeypatch)
    machine = Machine(monkeypatch)
    machine.restart("a")
    agents = Agents(machine, tmp_path)
    starting = agents.waiting("starting")
    agents.waiting("waiting", workspace=13)
    agents.working("homeless", project="home", workspace=None)
    machine.boot("b")
    assert machine.scan().complete
    machine.advance(
        {"event": "agent_starting", "key": str(starting), "launch_id": "first"}
    )
    before = machine.state()
    rows = {row["name"]: row for row in _status(capsys)["agents"]}
    assert rows["starting"]["status"] == "starting"
    assert rows["waiting"]["action"] == "wait"
    assert rows["homeless"]["status"] == "needs_you"
    assert rows["homeless"]["command"] == "sase agent show homeless"
    assert _run("resume", "homeless") == 1
    assert _run("resume", "--all") == 0
    assert machine.state() == before


@pytest.mark.parametrize("carried", [False, True])
def test_status_and_resume_after_settlement(
    work: Paused, carried: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    machine = work.machine
    if carried:
        machine.restart("c")
        # The fake successor acknowledges from the latest boot.
        work.txn.token = process_identity_token(work.txn.pid)
    before = machine.store.path.read_bytes()
    record = work.txn.record()
    lock = Path(work.turn.project_file + ".lock")
    lock.unlink(missing_ok=True)
    status = _status(capsys)
    assert status["status"] == ("recovering" if carried else "settled")
    assert status["restart_id"] == ("boot-c" if carried else "boot-b")
    assert status["scan_complete"] is not carried
    (agent,) = status["agents"]
    assert agent["restart_id"] == "boot-b"
    assert agent["name"] == "acme--3" and agent["status"] == "paused", agent
    assert agent["reason"] == "working" and agent["save_state"] == "verified"
    assert agent["expires_at"] > machine.now
    assert agent["action"] == "resume"
    assert agent["command"] == "sase reboot resume acme--3"
    assert _run("status") == 0
    text = capsys.readouterr().out
    assert "⏻ PAUSED · reboot" in text
    assert agent["command"] in text and "expires" in text
    assert ("Scan incomplete" in text) == carried
    for private in (
        "Finish the task",
        work.key,
        work.txn.hijack_id,
        "process_identity",
    ):
        assert private not in text + json.dumps(status)
    assert machine.store.path.read_bytes() == before and work.txn.record() == record
    assert not lock.exists() and not work.txn.provider_calls

    assert _run("resume", "acme") == 1
    assert not work.row()["resume_requested"]
    assert _run("resume", agent["name"]) == 0
    assert "continued" in capsys.readouterr().out
    assert work.txn.provider_calls[0]["workspace_dir"] == str(work.txn.workspace_dir)
    assert _status(capsys)["agents"][0]["status"] == "back"
    assert _run("resume", agent["name"]) == 1
    assert len(work.txn.provider_calls) == 1


def test_deferred_resume_is_saved_for_the_job(
    work: Paused, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(Readiness, "of_provider", lambda *args: "offline")
        assert _run("resume", "-a") == 0
    assert "deferred — offline" in capsys.readouterr().out
    assert work.row()["resume_requested"]
    (agent,) = _status(capsys)["agents"]
    assert agent["note"] == "offline" and agent["action"] == "wait"
    assert work.run().outcome == "back"
    assert len(work.txn.provider_calls) == 1


def test_named_and_bulk_resume_race_on_the_same_snapshot(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = successor.continue_turn
    ready = Barrier(2)

    def race(*args: Any, **kwargs: Any) -> ReturnResult:
        assert kwargs["resume"] == work.hold
        ready.wait(timeout=10)
        return original(*args, **kwargs)

    monkeypatch.setattr(successor, "continue_turn", race)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(_run, "resume", name) for name in ("acme--3", "--all")]
        assert 0 in [job.result() for job in jobs]
    assert work.row()["state"] == "back"
    assert len(work.txn.provider_calls) == 1


def test_failed_expiry_warning_and_unobserved_boot_are_visible(
    work: Paused, capsys: pytest.CaptureFixture[str]
) -> None:
    path = ledger.hijack_record_path(work.txn.hijack_id)
    receipt = path.parent / "expiry" / path.name
    receipt.parent.mkdir(exist_ok=True)
    receipt.write_text(json.dumps({"warning_error": "delivery failed token=private"}))
    work.machine.boot("c")
    (agent,) = _status(capsys)["agents"]
    assert agent["reason"] == "boot_changed" and agent["action"] != "resume"
    assert agent["warning_error"] == "delivery failed token=[REDACTED]"
    assert _run("status") == 0
    text = capsys.readouterr().out
    assert "Expiry warning failed" in text and "private" not in text
    assert work.machine.state().boot.boot_id == "b"


@pytest.mark.parametrize(
    "change", ["claim", "personal", "name", "expired", "dismissed", "missing"]
)
def test_invalid_holds_are_never_dispatched(
    work: Paused,
    change: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = ledger.hijack_record_path(work.txn.hijack_id)
    if change == "claim":
        spec = work.txn.project_file
        spec.write_text(spec.read_text().replace(" | PINNED", ""))
    elif change == "personal":
        change_json(path, lambda row: row.update(origin="person", restart_id=None))
    elif change == "name":
        change_json(
            work.txn.parent / "agent_meta.json", lambda row: row.update(name="later")
        )
    elif change == "expired":
        ledger.cas_advance_record(work.txn.record(), {"event": "expire"})
    elif change == "dismissed":
        pending = ledger.cas_advance_record(
            work.txn.record(), {"event": "begin_resolution", "action": "dismiss"}
        )
        ledger.cas_advance_record(pending, {"event": "complete_resolution"})
    else:
        path.unlink()

    monkeypatch.setattr(
        successor, "continue_turn", lambda *a, **kw: pytest.fail("launched")
    )
    (agent,) = _status(capsys)["agents"]
    if change in {"expired", "dismissed"}:
        assert agent["status"] == "stopped" and agent["reason"] == f"hold_{change}"
    assert agent["action"] != "resume"
    assert _run("resume", "acme--3") == 1
    assert _run("resume", "--all") == 1
    assert "skipped" in capsys.readouterr().out
    assert work.row()["state"] == "held" and not work.row()["resume_requested"]


def test_changed_ledger_after_status_before_consent(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = successor.continue_turn

    def race(*args: Any, **kwargs: Any) -> ReturnResult:
        assert kwargs["resume"] == work.hold
        ledger.cas_advance_record(work.txn.record(), {"event": "expire"})
        return original(*args, **kwargs)

    monkeypatch.setattr(successor, "continue_turn", race)
    assert _run("resume", "acme--3") == 1
    assert not work.txn.provider_calls and not work.row()["resume_requested"]


def test_bulk_uses_one_snapshot_and_reports_each_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    redirect_state(tmp_path, monkeypatch)
    machine = Machine(monkeypatch)
    machine.restart("a")
    agents = Agents(machine, tmp_path)
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    names = ["bad", "dup", "dup", "late", "ready"]
    turns = []
    for i, name in enumerate(names, 1):
        workspace = tmp_path / f"ws{i}"
        init_repo(workspace)
        directory = agents.working(
            name,
            project=f"proj{i}",
            workspace=i,
            pid=100 + i,
            workspace_dir=str(workspace),
            lifecycle_phase="finalizing" if name == "late" else "provider_running",
        )
        turn = turn_of_process([read_turn_records(directory)])
        claim = read_claims(turn.project_file)[-1]
        turns.append(replace(turn, claim=claim.to_line().strip()))

    def fail_save(record: Any) -> None:
        raise OSError("corrupt pack\nAPI_TOKEN=hidden")

    machine.restart("b")
    for turn, name in zip(turns, names, strict=True):
        with monkeypatch.context() as patch:
            if name == "late":
                patch.setattr(pause, "verify_workspace_snapshots", fail_save)
            result = pause.pause_turn(machine.store, "boot-b", turn)
        assert result.hijack_id and result.hold, result
        hijack = ledger.load_record(result.hijack_id)
        state = machine.state()
        assert state.record and hijack
        observed = hold_observation(state, turn, hijack)
        decision = judge_restart_hold(state.record, observed)
        machine.advance(
            {"event": "agent_decided", "verdict": decision["verdict"], "name": name}
        )

    calls = []

    def attempt(store: RebootStore, key: str, **kwargs: Any) -> ReturnResult:
        assert kwargs["resume"] == machine.state().agent_row(key)["hold"]
        calls.append(key)
        if key == turns[0].turn_dir:
            raise OSError("secret=hidden")
        if key == turns[3].turn_dir:
            return ReturnResult(key, "starting")
        return ReturnResult(key, "back")

    monkeypatch.setattr(successor, "continue_turn", attempt)
    status = _status(capsys)
    assert "hidden" not in json.dumps(status)
    late = status["agents"][3]
    assert late["finishing"] and late["save_state"] == "failed"
    assert late["save_reason"] == "corrupt pack"
    assert _run("resume", "dup") == 1 and not calls
    assert "Ambiguous" in capsys.readouterr().err

    assert _run("resume", "--all") == 1
    text = capsys.readouterr().out
    assert "bad · failed" in text and "hidden" not in text
    assert text.count("dup · skipped") == 2
    assert "unfinished commit" in text and "Work not saved (corrupt pack)" in text
    assert "late · queued" in text and "ready · continued" in text
    assert calls == [turns[i].turn_dir for i in (0, 3, 4)]


def test_exit_codes_distinguish_success_failure_cancel_and_partial_recovery() -> None:
    from sase.main._reboot_terminal import exit_code_for_result
    from sase.reboot.operation_models import Outcome, RebootResult
    from sase.reboot.rollback import Rollback

    assert exit_code_for_result(RebootResult(Outcome.RESTARTED, started=True)) == 0
    assert exit_code_for_result(RebootResult(Outcome.REFUSED)) == 1
    assert exit_code_for_result(RebootResult(Outcome.FAILED)) == 1
    assert (
        exit_code_for_result(
            RebootResult(Outcome.FAILED, started=True, rollback=Rollback(finished=True))
        )
        == 1
    )
    assert exit_code_for_result(RebootResult(Outcome.DECLINED)) == 130
    assert exit_code_for_result(RebootResult(Outcome.CANCELED)) == 130
    assert (
        exit_code_for_result(
            RebootResult(
                Outcome.CANCELED, started=True, rollback=Rollback(finished=True)
            )
        )
        == 130
    )
    assert (
        exit_code_for_result(
            RebootResult(
                Outcome.CANCELED, started=True, rollback=Rollback(finished=False)
            )
        )
        == 3
    )
    assert (
        exit_code_for_result(RebootResult(Outcome.FAILED, started=True, rollback=None))
        == 3
    )


def test_waiting_progress_deduplicates_and_shows_committing_and_working_counts(
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sase.main._reboot_terminal import TerminalRebootUI
    from sase.reboot.operation_models import Stage, Step
    from sase.reboot.preview_models import PreviewRow

    now = [0.0]
    with TerminalRebootUI(tty_path="/nonexistent/tty", monotonic=lambda: now[0]) as ui:
        step = Step(
            Stage.WAITING,
            rows=(
                PreviewRow("fin", "finish_first", "finishing"),
                PreviewRow("wrk", "pause", "working"),
            ),
            seconds=180.0,
        )
        ui.progress(step)
        now[0] = 2.0
        ui.progress(step)  # Suppressed within 30s for identical rows.
        now[0] = 35.0
        ui.progress(replace(step, seconds=145.0))  # Emitted after 30s.
        ui.progress(
            Step(
                Stage.CHANGED,
                rows=(PreviewRow("late", "needs_user", "no workspace"),),
            )
        )
        ui.progress(
            Step(
                Stage.NOT_SAVED,
                rows=(PreviewRow("wrk", "unsaved", "snapshot failed"),),
                done=0,
                total=1,
            )
        )
    out = capsys.readouterr().out
    assert out.count("Waiting for") == 2
    assert "1 finishing agent (committing: fin)" in out
    assert "1 working agent (wrk)" in out
    assert "Local work changed since preview:" in out
    assert "late (needs you afterwards) — no workspace" in out
    assert "Not saved (0/1 saved): wrk — snapshot failed" in out


def test_real_preview_refusal_prints_once_without_duplicate_problems(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from tests.test_reboot_preview import Service

    service = Service(tmp_path, monkeypatch)
    service.linger = service.linger.__class__(0, "no")
    machine = Machine(monkeypatch)
    machine.boot("test")
    parsed = create_parser(only="reboot").parse_args(["reboot", "-y"])
    assert handle_reboot_command(parsed, tty_path="/nonexistent/tty") == 1
    captured = capsys.readouterr()
    assert captured.out.count("Cannot confirm user lingering") == 1
    assert "Cannot confirm user lingering" not in captured.err
