"""The PostToolUse hook that shows bead changes to the root Claude agent.

Claude runs the hook as ``<sys.executable> -I <path>``, so these tests do too:
each one gives the real script a payload on stdin and reads what it prints.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from sase.bead.changes.render import render_change_notice
from sase.bead.changes.reminder import pending_change_reminder
from sase.core.bead_changes_facade import (
    BeadChange,
    publish_change_signal,
    read_session_record,
    update_session_record,
)
from sase.core.rust import require_rust_binding
from sase.core.time import get_timezone
from sase.llm_provider import _claude_bead_change_hook as hook
from sase.main import bead_change_reminder as command_reminder

SESSION = "tester.box.worker"
BEAD = "demo-1.2"
ROOT_PAYLOAD = {
    "session_id": "2f1c",
    "hook_event_name": "PostToolUse",
    "tool_name": "Read",
    "tool_input": {"file_path": "/tmp/été.txt"},
    "tool_response": {"type": "text"},
}

RunHook = Callable[..., subprocess.CompletedProcess[str]]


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


def _context(result: subprocess.CompletedProcess[str]) -> str:
    """Return the text the hook gives the model."""
    output = json.loads(result.stdout)["hookSpecificOutput"]
    assert set(output) == {"hookEventName", "additionalContext"}
    assert output["hookEventName"] == "PostToolUse"
    return output["additionalContext"]


@pytest.fixture
def run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RunHook:
    """Run the hook in a turn whose session began tracking at event ``e0``."""
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    update_session_record(SESSION, BEAD, baseline_event_ids=["e0"])

    def run_hook(
        payload: object = ROOT_PAYLOAD, *options: str, **env: str
    ) -> subprocess.CompletedProcess[str]:
        raw = payload if isinstance(payload, str) else json.dumps(payload)
        result = subprocess.run(
            [sys.executable, "-I", *options, str(hook.__file__)],
            input=raw,
            env={
                **os.environ,
                # The suite pins its timezone inside this process only.
                "TZ": str(get_timezone()),
                "SASE_AGENT_TURN_SESSION": SESSION,
                "SASE_BEAD_ID": BEAD,
                **env,
            },
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=tmp_path,
            timeout=120,
        )
        assert result.returncode == 0
        return result

    return run_hook


def test_the_root_agent_gets_the_shared_notice_once(run: RunHook) -> None:
    changes = [_change("e1"), _change("e2", "canceled")]
    _publish(*changes)

    first = run()
    second = run()

    assert _context(first) == "\n".join(render_change_notice(BEAD, changes))
    assert _context(first).startswith(f"◈ BEAD CANCELED · {BEAD} · 2 unread changes\n")
    assert _shown() == {"e1", "e2"}
    assert second.stdout == ""


def test_a_new_change_is_shown_with_the_ones_still_unread(run: RunHook) -> None:
    _publish(_change("e1"))
    run()
    _publish(_change("e2"))

    assert f"◈ BEAD CHANGED · {BEAD} · 2 unread changes\n" in _context(run())
    assert run().stdout == ""


def test_a_notice_a_sase_command_printed_is_not_repeated(run: RunHook) -> None:
    _publish(_change("e1"))
    reminder = pending_change_reminder(SESSION, BEAD)
    assert reminder is not None
    reminder.mark_shown()

    assert run().stdout == ""


@pytest.mark.parametrize("step", ["read_event_ids", "written_event_ids"])
def test_a_change_the_session_read_or_made_is_quiet(run: RunHook, step: str) -> None:
    _publish(_change("e0"), _change("e1"))
    update_session_record(SESSION, BEAD, **{step: ["e1"]})

    assert run().stdout == ""


def test_a_helper_sees_nothing_and_leaves_the_notice_for_the_root(
    run: RunHook,
) -> None:
    _publish(_change("e1"))

    helper = run({**ROOT_PAYLOAD, "agent_id": "a1", "agent_type": "Explore"})

    assert (helper.stdout, helper.stderr) == ("", "")
    assert _shown() == frozenset()
    assert _context(run())


@pytest.mark.parametrize(
    "payload", ["", "not json", '{"tool_name": "Read"', "null", "[]", '"text"', "7"]
)
def test_a_malformed_payload_is_quiet(run: RunHook, payload: str) -> None:
    _publish(_change("e1"))

    result = run(payload)

    assert (result.stdout, result.stderr) == ("", "")
    assert _shown() == frozenset()


@pytest.mark.parametrize(
    "env",
    [
        {"SASE_AGENT_TURN_SESSION": ""},
        {"SASE_AGENT_TURN_SESSION": "tester.box.stranger"},
        {"SASE_BEAD_ID": "demo-2"},
        {"SASE_BEAD_ID": "", "SASE_ARTIFACTS_DIR": ""},
        {"SASE_BEAD_ID": "", "SASE_ARTIFACTS_DIR": "/nonexistent"},
        *({name: "1"} for name in hook._QUIET_ENV_VARS),
    ],
)
def test_nobody_else_gets_the_notice(run: RunHook, env: dict[str, str]) -> None:
    _publish(_change("e1"))

    result = run(**env)

    assert (result.stdout, result.stderr) == ("", "")
    assert _shown() == frozenset()


@pytest.mark.parametrize("damage", ["signal", "record", "unreadable", "unseeded"])
def test_a_missing_or_damaged_ledger_is_quiet(run: RunHook, damage: str) -> None:
    _publish(_change("e1"))
    signal, record = map(Path, hook._ledger_paths(SESSION, BEAD))
    if damage == "signal":
        signal.write_text('{"events": [', encoding="utf-8")
    elif damage == "record":
        record.write_text("[]", encoding="utf-8")
    elif damage == "unreadable":
        signal.unlink()
        signal.mkdir()
    else:
        record.unlink()
        update_session_record(SESSION, BEAD, shown_event_ids=["e9"])

    result = run()

    assert (result.stdout, result.stderr) == ("", "")


def test_the_bead_can_come_from_the_runs_metadata(run: RunHook, tmp_path: Path) -> None:
    _publish(_change("e1"))
    meta = {"bead_id": "demo-1", "phase_bead_id": BEAD}
    (tmp_path / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")

    result = run(SASE_BEAD_ID="", SASE_ARTIFACTS_DIR=str(tmp_path))

    assert BEAD in _context(result)


def test_a_follower_hears_people_and_not_other_agents(
    run: RunHook, tmp_path: Path
) -> None:
    (tmp_path / "agent_meta.json").write_text(
        json.dumps({"launch_bead_id": BEAD, "follows": [BEAD]}), encoding="utf-8"
    )
    env = {"SASE_BEAD_ID": "", "SASE_ARTIFACTS_DIR": str(tmp_path)}
    _publish(_change("e1", origin="agent"))
    assert run(**env).stdout == ""

    changes = [_change("e2"), _change("e3", origin="bridge")]
    _publish(*changes)

    notice = _context(run(**env))
    assert notice == "\n".join(render_change_notice(BEAD, changes, role="follower"))
    assert _shown() == {"e2", "e3"}
    assert run(**env).stdout == ""
    # The owner hears about all three.
    assert "3 unread changes" in _context(run())


@pytest.mark.parametrize(
    "meta", [{"launch_bead_id": BEAD}, {"follows": BEAD}, {"follows": [None, " "]}]
)
def test_a_launch_bead_alone_is_not_followed(
    run: RunHook, tmp_path: Path, meta: dict[str, object]
) -> None:
    _publish(_change("e1"))
    (tmp_path / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")

    result = run(SASE_BEAD_ID="", SASE_ARTIFACTS_DIR=str(tmp_path))

    assert (result.stdout, result.stderr) == ("", "")


def test_a_phase_bead_wins_over_a_general_one(run: RunHook) -> None:
    _publish(_change("e1"))

    assert _context(run(SASE_BEAD_ID="demo-1", SASE_PHASE_BEAD_ID=BEAD))


def test_a_quiet_check_never_loads_sase(run: RunHook) -> None:
    """It runs after every tool call, so it must not cost an import of sase."""
    _publish(_change("e1"))
    loud = run(ROOT_PAYLOAD, "-X", "importtime")
    quiet = run(ROOT_PAYLOAD, "-X", "importtime")

    assert "sase.bead.changes.reminder" in loud.stderr
    assert "json" in quiet.stderr
    assert "sase" not in quiet.stderr


@pytest.mark.parametrize("bead_id", ["demo-1.2", "Demo-1", "bob:été/1"])
def test_the_hook_reads_the_files_core_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, bead_id: str
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path))
    paths = require_rust_binding("bead_change_ledger_paths")(
        str(tmp_path / "bead_changes"), SESSION, bead_id
    )

    assert hook._ledger_paths(SESSION, bead_id) == (
        paths["signal_path"],
        paths["record_path"],
    )


def test_the_hook_and_the_commands_stay_quiet_in_the_same_places() -> None:
    assert hook._QUIET_ENV_VARS == command_reminder._QUIET_ENV_VARS
