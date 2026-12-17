"""``sase agent show`` live status matches ``sase agent list``."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest

from sase.agent.names import NamedAgent
from sase.agents import cli_list, cli_show
from sase.integrations._agent_list_entry_models import AgentWaitInfo
from tests._live_list_entry_helpers import live_entry


def test_show_prints_waiting_blockers_not_running(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text("{}", encoding="utf-8")
    (artifacts / "raw_prompt.md").write_text(
        "wait for sase-1yx.8 then ship", encoding="utf-8"
    )
    agent = NamedAgent(
        name="sase-1yx.10",
        artifacts_dir=str(artifacts),
        is_done=False,
        outcome=None,
    )
    entry = live_entry(
        artifacts_dir=str(artifacts),
        wait=AgentWaitInfo(wait_for=("sase-1yx.8",), wait_for_beads=("sase-1yx.8",)),
    )
    monkeypatch.setattr(cli_show, "find_named_agent", lambda _name: agent)
    monkeypatch.setattr(cli_show, "live_list_entry_for_dir", lambda *_a, **_k: entry)
    monkeypatch.setenv("COLUMNS", "200")
    cli_show.handle_agents_show(argparse.Namespace(name="sase-1yx.10"))
    out = capsys.readouterr().out
    assert "WAITING" in out
    assert "RUNNING" not in out.split("Status:", 1)[-1].split("Artifacts dir:", 1)[0]
    assert "Agent: sase-1yx.8" in out
    assert "Bead: sase-1yx.8" in out
    assert "wait for sase-1yx.8 then ship" in out


def test_show_prints_queue_rank_and_hold(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text("{}", encoding="utf-8")
    agent = NamedAgent(
        name="queued-agent",
        artifacts_dir=str(artifacts),
        is_done=False,
        outcome=None,
    )
    entry = live_entry(
        name="queued-agent",
        status="QUEUED",
        status_bucket="Queued",
        artifacts_dir=str(artifacts),
        wait=AgentWaitInfo(
            slot_requested_at="2026-12-17T12:00:00Z",
            runner_slot_queue_position=3,
            runner_slot_queue_size=4,
            held_by="sase-hold",
        ),
    )
    monkeypatch.setattr(cli_show, "find_named_agent", lambda _name: agent)
    monkeypatch.setattr(cli_show, "live_list_entry_for_dir", lambda *_a, **_k: entry)
    monkeypatch.setenv("COLUMNS", "200")
    cli_show.handle_agents_show(argparse.Namespace(name="queued-agent"))
    out = capsys.readouterr().out
    assert "QUEUED" in out
    assert "Queue: 3 of 4" in out
    assert "Hold: sase-hold" in out


def test_show_omits_stale_wait_after_release(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text("{}", encoding="utf-8")
    agent = NamedAgent(
        name="sase-1yx.10",
        artifacts_dir=str(artifacts),
        is_done=False,
        outcome=None,
    )
    entry = live_entry(
        status="RUNNING",
        status_bucket="Running",
        artifacts_dir=str(artifacts),
        wait=AgentWaitInfo(wait_for=("sase-1yx.8",)),
    )
    monkeypatch.setattr(cli_show, "find_named_agent", lambda _name: agent)
    monkeypatch.setattr(cli_show, "live_list_entry_for_dir", lambda *_a, **_k: entry)
    monkeypatch.setenv("COLUMNS", "200")
    cli_show.handle_agents_show(argparse.Namespace(name="sase-1yx.10"))
    out = capsys.readouterr().out
    status_block = out.split("Status:", 1)[-1].split("Artifacts dir:", 1)[0]
    assert "RUNNING" in status_block
    assert "WAITING" not in status_block
    assert "Agent:" not in status_block


def test_show_unavailable_when_live_row_vanishes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text("{}", encoding="utf-8")
    agent = NamedAgent(
        name="ghost",
        artifacts_dir=str(artifacts),
        is_done=False,
        outcome=None,
    )
    monkeypatch.setattr(cli_show, "find_named_agent", lambda _name: agent)
    monkeypatch.setattr(cli_show, "live_list_entry_for_dir", lambda *_a, **_k: None)
    monkeypatch.setenv("COLUMNS", "200")
    cli_show.handle_agents_show(argparse.Namespace(name="ghost"))
    assert "UNAVAILABLE" in capsys.readouterr().out


def test_show_uses_done_marker_when_live_row_vanished(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text("{}", encoding="utf-8")
    (artifacts / "done.json").write_text(
        json.dumps({"outcome": "completed"}), encoding="utf-8"
    )
    agent = NamedAgent(
        name="finished",
        artifacts_dir=str(artifacts),
        is_done=False,
        outcome=None,
    )
    monkeypatch.setattr(cli_show, "find_named_agent", lambda _name: agent)
    monkeypatch.setattr(cli_show, "live_list_entry_for_dir", lambda *_a, **_k: None)
    monkeypatch.setenv("COLUMNS", "200")
    cli_show.handle_agents_show(argparse.Namespace(name="finished"))
    assert "DONE (completed)" in capsys.readouterr().out


def test_show_matches_list_json_for_the_same_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    waiting_dir = str(tmp_path / "wait-dir")
    other_dir = str(tmp_path / "other-dir")
    waiting = live_entry(
        name="sase-1yx.10",
        artifacts_dir=waiting_dir,
        wait=AgentWaitInfo(wait_for=("sase-1yx.8",)),
    )
    other = live_entry(
        name="sase-1yx.10",
        artifacts_dir=other_dir,
        status="RUNNING",
        status_bucket="Running",
        pid=99,
        prompt="a different same-name run",
    )
    artifacts = tmp_path / "wait-dir"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text("{}", encoding="utf-8")
    agent = NamedAgent(
        name="sase-1yx.10",
        artifacts_dir=waiting_dir,
        is_done=False,
        outcome=None,
    )
    monkeypatch.setattr(cli_show, "find_named_agent", lambda _name: agent)
    monkeypatch.setattr(cli_show, "live_list_entry_for_dir", lambda path, **_k: waiting)
    monkeypatch.setattr(
        cli_list,
        "agent_list_entries",
        lambda **_k: [waiting, other],
    )
    monkeypatch.setenv("COLUMNS", "200")
    cli_list.handle_agents_list(argparse.Namespace(json=True, all=False, project=None))
    listed = json.loads(capsys.readouterr().out)
    by_dir = {row["artifacts_dir"]: row for row in listed}
    assert by_dir[waiting_dir]["status"] == "WAITING"
    assert by_dir[other_dir]["status"] == "RUNNING"
    cli_show.handle_agents_show(argparse.Namespace(name="sase-1yx.10"))
    shown = capsys.readouterr().out
    status_block = shown.split("Status:", 1)[-1].split("Artifacts dir:", 1)[0]
    assert "WAITING" in status_block
    assert "RUNNING" not in status_block
