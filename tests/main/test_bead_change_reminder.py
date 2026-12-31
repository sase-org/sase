"""The bead change reminder at the end of a ``sase`` command.

Most tests run the real ``main`` in a child process with a stand-in command,
because output order, exit codes and pipes only behave for real there.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from sase.agent.env_hygiene import scrub_agent_identity_env
from sase.core.bead_changes_facade import (
    BeadChange,
    publish_change_signal,
    read_session_record,
    update_session_record,
)
from sase.core.rust import require_rust_binding
from sase.env_contracts import SASE_AGENT_TURN_SESSION_ENV
from sase.main import bead_change_reminder as reminder_module
from sase.main.bead_change_reminder import (
    SASE_AGENT_TURN_COMMAND_PID_ENV,
    claim_bead_change_reminder,
)

SESSION = "tester.box.worker"
BEAD = "demo-1.2"
HEADING = f"◈ BEAD CHANGED · {BEAD} · "
READ_COMMAND = f'sase bead read {BEAD} -r "Review bead changes"'

#: Runs ``main`` with the test's code in place of the dispatched command.
_DRIVER = """
import json, os, subprocess, sys
from sase.main import entry

def command(hit):
{body}

entry._main = command
sys.argv = ["sase", "demo"]
entry.main()
"""

RunCommand = Callable[..., subprocess.CompletedProcess[str]]


def _change(
    event_id: str, kind: str = "note_added", *, origin: str = "human"
) -> BeadChange:
    return BeadChange(event_id, kind, origin, "owner", "2026-08-01T10:12:00Z")


def _publish(*changes: BeadChange) -> None:
    publish_change_signal(BEAD, list(changes))


def _shown() -> frozenset[str]:
    record = read_session_record(SESSION, BEAD)
    assert record is not None
    return record.shown


def _driver(body: str) -> list[str]:
    indented = "\n".join(f"    {line}" for line in body.splitlines())
    return [sys.executable, "-c", _DRIVER.format(body=indented)]


@pytest.fixture
def agent_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    """An agent's turn on a bead its session started tracking at event ``e0``."""
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    # Away from this repo, whose own config may print a trust notice.
    monkeypatch.chdir(tmp_path)
    update_session_record(SESSION, BEAD, baseline_event_ids=["e0"])
    return {
        **os.environ,
        "SASE_AGENT_NAME": "worker",
        "SASE_AGENT_TURN_SESSION": SESSION,
        "SASE_BEAD_ID": BEAD,
    }


@pytest.fixture
def run(agent_env: dict[str, str]) -> RunCommand:
    def run_command(
        body: str = "sys.exit(0)", *, merged: bool = False, **env: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            _driver(body),
            env={**agent_env, **env},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT if merged else subprocess.PIPE,
            text=True,
            encoding="utf-8",
            timeout=120,
        )

    return run_command


def test_json_output_still_parses(run: RunCommand) -> None:
    _publish(_change("e1"))

    result = run("print(json.dumps({'ok': True}))\nsys.exit(0)")

    assert result.returncode == 0
    assert json.loads(result.stdout) == {"ok": True}
    assert result.stderr.startswith(f"{HEADING}1 unread change\n")
    assert result.stderr.endswith(f"    {READ_COMMAND}\n")
    assert _shown() == {"e1"}


@pytest.mark.parametrize(
    ("body", "last_output"),
    [
        ("print('out')\nsys.exit(0)", "out"),
        ("print('out')\nsys.exit(3)", "out"),
        ("print('out')\nsys.exit('it failed')", "it failed"),
        ("print('out')\nraise RuntimeError('it broke')", "RuntimeError: it broke"),
    ],
)
def test_the_notice_comes_last_and_keeps_the_exit_code(
    run: RunCommand, body: str, last_output: str
) -> None:
    without = run(body, merged=True)
    _publish(_change("e1"))

    result = run(body, merged=True)

    assert result.returncode == without.returncode
    assert HEADING not in without.stdout
    output, heading, notice = result.stdout.partition(HEADING)
    assert last_output in output
    assert heading
    assert notice.endswith(f"    {READ_COMMAND}\n")
    assert _shown() == {"e1"}


def test_only_the_outermost_command_prints(run: RunCommand) -> None:
    _publish(_change("e1"))
    nested = _driver("sys.exit(0)")

    result = run(
        f"inner = subprocess.run({nested!r}, capture_output=True, text=True)\n"
        "print(json.dumps([inner.returncode, inner.stdout, inner.stderr]))\n"
        "sys.exit(0)"
    )

    assert json.loads(result.stdout) == [0, "", ""]
    assert result.stderr.count(HEADING) == 1


@pytest.mark.parametrize(
    "env",
    [
        {"SASE_MONITOR_ID": "m1"},
        {"SASE_TOOL_RUN_ID": "r1"},
        {"SASE_NATIVE_HELPER": "1"},
        # A person, and a job or finalizer acting under an agent's name.
        {"SASE_AGENT_TURN_SESSION": "", "SASE_AGENT_NAME": ""},
        {"SASE_AGENT_TURN_SESSION": ""},
        {"SASE_AGENT_TURN_SESSION": "tester.box.stranger"},
        {"SASE_BEAD_ID": "demo-2"},
    ],
)
def test_nobody_else_sees_the_notice(run: RunCommand, env: dict[str, str]) -> None:
    _publish(_change("e1"))

    result = run("print('out')\nsys.exit(0)", **env)

    assert (result.stdout, result.stderr, result.returncode) == ("out\n", "", 0)
    assert _shown() == frozenset()


def test_a_helper_sase_cannot_recognize_leaves_the_parent_a_reminder(
    run: RunCommand,
) -> None:
    """Outside Claude a helper's command looks exactly like its parent's."""
    _publish(_change("e1"))
    helper = run()
    parent = run()

    assert "+ note from the user" in helper.stderr
    assert parent.stderr == f"{HEADING}1 unread change · {READ_COMMAND}\n"


def test_a_follower_hears_people_and_not_other_agents(
    run: RunCommand, tmp_path: Path
) -> None:
    (tmp_path / "agent_meta.json").write_text(
        json.dumps({"launch_bead_id": BEAD, "follows": [BEAD]}), encoding="utf-8"
    )
    env = {"SASE_BEAD_ID": "", "SASE_ARTIFACTS_DIR": str(tmp_path)}
    _publish(_change("e1", origin="agent"))
    assert run(**env).stderr == ""

    _publish(_change("e2", origin="bridge"))

    heading = f"◈ BEAD CHANGED · {BEAD} (the bead you follow) · 1 unread change"
    assert run(**env).stderr.startswith(f"{heading}\n  + note from the user ")
    assert run(**env).stderr == f"{heading} · {READ_COMMAND}\n"
    assert _shown() == {"e2"}


def test_a_new_change_brings_back_the_full_notice(run: RunCommand) -> None:
    _publish(_change("e1"))
    run()
    _publish(_change("e2", "canceled"))

    result = run()

    heading, first, second, *_ = result.stderr.splitlines()
    assert heading == f"◈ BEAD CANCELED · {BEAD} · 2 unread changes"
    assert first.startswith("  + note from the user   ")
    assert second.startswith("  ✗ canceled by the user   ")
    assert _shown() == {"e1", "e2"}


@pytest.mark.parametrize("stdout", ["closed", "full"])
def test_failed_output_exits_as_it_would_without_a_notice(
    agent_env: dict[str, str], stdout: str
) -> None:
    def exit_code() -> tuple[int, str]:
        target = "/dev/full" if stdout == "full" else os.devnull
        with open(target, "w", encoding="utf-8") as sink:
            result = subprocess.run(
                _driver("print('out')\nsys.exit(0)"),
                env=agent_env,
                stdout=sink,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                timeout=120,
                preexec_fn=(lambda: os.close(1)) if stdout == "closed" else None,
            )
        return result.returncode, result.stderr

    without, _ = exit_code()
    _publish(_change("e1"))
    code, errors = exit_code()

    assert code == without
    assert HEADING in errors


@pytest.mark.parametrize("closed", [True, False])
def test_an_unwritten_notice_is_not_recorded_as_shown(
    agent_env: dict[str, str], closed: bool
) -> None:
    _publish(_change("e1"))
    reader, writer = os.pipe()
    os.close(reader)
    try:
        result = subprocess.run(
            _driver("print('out')\nsys.exit(4)"),
            env=agent_env,
            stdout=subprocess.PIPE,
            stderr=writer,
            text=True,
            timeout=120,
            preexec_fn=(lambda: os.close(2)) if closed else None,
        )
    finally:
        os.close(writer)

    assert (result.stdout, result.returncode) == ("out\n", 4)
    assert _shown() == frozenset()


@pytest.mark.parametrize("signal", ["missing", "seen", "damaged"])
def test_a_quiet_check_loads_neither_the_store_nor_rust(
    run: RunCommand, tmp_path: Path, signal: str
) -> None:
    if signal != "missing":
        _publish(_change("e0"))
    if signal == "damaged":
        path = tmp_path / ".sase" / "bead_changes" / "signals" / f"{BEAD}.json"
        path.write_text('{"events": [', encoding="utf-8")

    result = run(
        "import atexit\n"
        "atexit.register(lambda: print(json.dumps(sorted(sys.modules))))\n"
        "sys.exit(0)"
    )

    assert result.stderr == ""
    loaded = json.loads(result.stdout)
    assert "sase.main.bead_change_reminder" in loaded
    assert not {"sase.bead", "sase_core_rs", "sase.core.rust"} & set(loaded)


def test_an_unreadable_ledger_never_breaks_the_command(
    run: RunCommand, tmp_path: Path
) -> None:
    (tmp_path / ".sase" / "bead_changes" / "signals" / f"{BEAD}.json").mkdir(
        parents=True
    )

    result = run("print('out')\nsys.exit(5)")

    assert (result.stdout, result.returncode) == ("out\n", 5)
    assert HEADING not in result.stderr


@pytest.mark.parametrize("bead_id", ["demo-1.2", "Demo-1", "bob:été/1"])
def test_the_check_reads_the_files_core_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bead_id: str
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    paths = require_rust_binding("bead_change_ledger_paths")(
        str(tmp_path / "bead_changes"), SESSION, bead_id
    )

    signal, record = reminder_module._ledger_paths(SESSION, bead_id)

    assert str(signal) == paths["signal_path"]
    assert str(record) == paths["record_path"]


def test_a_launched_agent_starts_without_its_parents_turn() -> None:
    """Otherwise every command of a child agent would look nested and stay quiet."""
    env = {
        SASE_AGENT_TURN_SESSION_ENV: SESSION,
        SASE_AGENT_TURN_COMMAND_PID_ENV: "4242",
    }

    scrub_agent_identity_env(env)

    assert env == {}


def test_a_command_that_replaces_itself_keeps_its_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(SASE_AGENT_TURN_SESSION_ENV, SESSION)
    monkeypatch.setenv(SASE_AGENT_TURN_COMMAND_PID_ENV, str(os.getpid()))
    assert claim_bead_change_reminder()

    monkeypatch.setenv(SASE_AGENT_TURN_COMMAND_PID_ENV, str(os.getppid()))
    assert not claim_bead_change_reminder()
