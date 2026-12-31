"""A monitor's follow-up starts by naming what changed on its bead."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

import sase.monitor.followup as followup_module
from sase.agent.launch_types import AgentLaunchResult
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.core.bead_changes_facade import (
    BeadChange,
    BeadSessionRecord,
    publish_change_signal,
    read_session_record,
    update_session_record,
)

from ._followup_fixtures import (
    _SETTLE_TIMEOUT,
    _capture_with_output,
    _fake_result,
    _promote_and_start_monitor,
    _sandbox_home as _sandbox_home,
)

BEAD = "demo-1"
SESSION = "tester.box.acme"
HEADING = f"◈ BEAD CHANGED · {BEAD} · 1 unread change"


@pytest.fixture
def monitor_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    """A finished monitor on a bead that changed while it ran."""
    owner = AgentOwnerIdentity("tester", "box")
    monkeypatch.setattr("sase.config.get_agent_owner_identity", lambda: owner)
    real_popen = subprocess.Popen
    artifacts_dir, _, _ = _promote_and_start_monitor(tmp_path, monkeypatch)
    # Starting the monitor fakes every child process. A failed launch runs git.
    monkeypatch.setattr(subprocess, "Popen", real_popen)
    meta_path = Path(artifacts_dir) / "agent_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta_path.write_text(json.dumps({**meta, "bead_id": BEAD}), encoding="utf-8")
    update_session_record(SESSION, BEAD, baseline_event_ids=["e0"])
    publish_change_signal(
        BEAD,
        [BeadChange("e1", "note_added", "human", "owner", "2026-08-12T14:10:00Z")],
    )
    return artifacts_dir


def _launch(
    monitor_dir: str,
    monkeypatch: pytest.MonkeyPatch,
    *,
    error: Exception | None = None,
) -> tuple[bool, str]:
    prompts: list[str] = []

    def spawn(**kwargs: Any) -> AgentLaunchResult:
        prompts.append(kwargs["prompt"])
        if error is not None:
            raise error
        return _fake_result()

    monkeypatch.setattr(followup_module, "spawn_agent_subprocess", spawn)
    result = followup_module.launch_followup_agent(
        monitor_dir,
        json.loads((Path(monitor_dir) / "agent_meta.json").read_text()),
        monitor_state="completed",
        exit_code=0,
        elapsed_seconds=1.0,
        capture=_capture_with_output(monitor_dir, "done\n"),
        project_name="proj",
        settle_timeout_seconds=_SETTLE_TIMEOUT,
    )
    return result.launched, prompts[0]


def _record() -> BeadSessionRecord:
    record = read_session_record(SESSION, BEAD)
    assert record is not None
    return record


def test_the_follow_up_leads_with_the_change(
    monitor_dir: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    launched, prompt = _launch(monitor_dir, monkeypatch)

    assert launched
    assert prompt.index(HEADING) < prompt.index("# Monitored command finished")
    assert f'sase bead read {BEAD} -r "Review bead changes"' in prompt
    # Naming the change is not reading it.
    assert _record().shown == {"e1"}
    assert "e1" not in _record().seen


@pytest.mark.parametrize("origin", ["human", "agent"])
def test_a_followers_follow_up_leads_with_what_people_changed(
    monitor_dir: str, monkeypatch: pytest.MonkeyPatch, origin: str
) -> None:
    meta_path = Path(monitor_dir) / "agent_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    del meta["bead_id"]
    meta_path.write_text(json.dumps({**meta, "follows": [BEAD]}), encoding="utf-8")
    publish_change_signal(
        BEAD,
        [BeadChange("e2", "note_added", origin, "x", "2026-08-12T14:11:00Z")],
    )

    launched, prompt = _launch(monitor_dir, monkeypatch)

    assert launched
    count = "1 unread change" if origin == "agent" else "2 unread changes"
    assert f"◈ BEAD CHANGED · {BEAD} (the bead you follow) · {count}\n" in prompt


def test_a_change_the_session_already_read_is_left_out(
    monitor_dir: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    update_session_record(SESSION, BEAD, read_event_ids=["e1"])

    launched, prompt = _launch(monitor_dir, monkeypatch)

    assert launched
    assert "◈" not in prompt


def test_a_follow_up_that_never_started_showed_nothing(
    monitor_dir: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    launched, prompt = _launch(monitor_dir, monkeypatch, error=OSError("no fork"))

    assert not launched
    assert HEADING in prompt
    assert _record().shown == frozenset()


def test_a_broken_ledger_does_not_stop_the_follow_up(
    monitor_dir: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object) -> None:
        raise OSError("ledger is gone")

    monkeypatch.setattr("sase.bead.changes.reminder.read_session_record", broken)

    launched, prompt = _launch(monitor_dir, monkeypatch)

    assert launched
    assert "◈" not in prompt
