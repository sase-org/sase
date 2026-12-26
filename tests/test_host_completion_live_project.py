"""Real compiled-binding verdicts for live project turns without running markers."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from sase.agent import _host_completion_history, host_completion
from sase.core.agent_scan_facade import scan_agent_artifact_dirs
from sase.core.agent_scan_wire import AgentArtifactIndexCompletenessWire
from tests._host_completion_fakes import patch_projects_root


def _write_project_turn(
    projects_dir: Path,
    *,
    timestamp: str,
    name: str,
    pid: int | None,
    workspace_num: int = 7,
    agent_session: str | None = None,
    stopped_at: str | None = None,
    done: dict[str, object] | None = None,
) -> Path:
    artifact_dir = projects_dir / "demo" / "artifacts" / "ace-run" / timestamp
    artifact_dir.mkdir(parents=True, exist_ok=True)
    meta: dict[str, object] = {
        "name": name,
        "workspace_num": workspace_num,
    }
    if pid is not None:
        meta["pid"] = pid
        meta["process_identity"] = f"boot:{pid}"
    if agent_session is not None:
        meta["agent_session"] = agent_session
    if stopped_at is not None:
        meta["stopped_at"] = stopped_at
    (artifact_dir / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if done is not None:
        (artifact_dir / "done.json").write_text(json.dumps(done), encoding="utf-8")
    return artifact_dir


def _write_project_claims(
    projects_dir: Path, claims: list[tuple[int, int, str]]
) -> None:
    project_file = projects_dir / "demo" / "demo.sase"
    project_file.parent.mkdir(parents=True, exist_ok=True)
    lines = ["RUNNING:"]
    for workspace_num, pid, timestamp in claims:
        lines.append(f"  #{workspace_num} | {pid} | run | demo | {timestamp}")
    project_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_lookup_real_verdict_recognizes_live_project_and_successor_without_running_marker(
    monkeypatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "projects"
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        root_dir = _write_project_turn(
            projects_dir,
            timestamp="20261219082151",
            name="worker",
            pid=proc.pid,
            done={"outcome": "completed", "model": "gpt-test"},
        )
        successor_dir = _write_project_turn(
            projects_dir,
            timestamp="20261219083000",
            name="worker--1",
            pid=proc.pid,
            agent_session="worker",
        )
        _write_project_claims(projects_dir, [(7, proc.pid, "20261219083000")])

        assert not (root_dir / "running.json").exists()
        assert not (successor_dir / "running.json").exists()

        patch_projects_root(monkeypatch, projects_dir)
        monkeypatch.setattr(
            _host_completion_history,
            "default_agent_artifact_index_path",
            lambda *_a, **_k: tmp_path / "agent_artifact_index.sqlite",
        )
        monkeypatch.setattr(
            host_completion,
            "find_named_agent",
            lambda *_a, **_k: SimpleNamespace(
                name="worker", artifacts_dir=str(root_dir)
            ),
        )

        # Latest turn is the live successor without running.json via real index.
        live = host_completion.lookup("worker")
        assert live is not None
        assert live.verdict == "running"
        assert live.latest_turn == "worker--1"

        # Single-turn project record without running.json (direct scan + real verdict).
        direct_scan = replace(
            scan_agent_artifact_dirs(projects_dir, [str(successor_dir)]),
            index_completeness=AgentArtifactIndexCompletenessWire(
                complete_history=True,
                source_reconciled=True,
            ),
        )
        monkeypatch.setattr(
            _host_completion_history,
            "query_agent_artifact_index",
            lambda *_a, **_k: direct_scan,
        )
        single = host_completion.lookup("worker")
        assert single is not None
        assert single.verdict == "running"

        # Mismatched claim PID must fail closed to unknown.
        _write_project_claims(projects_dir, [(7, proc.pid + 1, "20261219083000")])
        mismatched = host_completion.lookup("worker")
        assert mismatched is not None
        assert mismatched.verdict == "unknown"

        # Restoring matching claim with stopped_at must stay unknown.
        _write_project_claims(projects_dir, [(7, proc.pid, "20261219083000")])
        _write_project_turn(
            projects_dir,
            timestamp="20261219083000",
            name="worker--1",
            pid=proc.pid,
            agent_session="worker",
            stopped_at="2026-12-19T08:31:00Z",
        )
        stopped_scan = replace(
            scan_agent_artifact_dirs(projects_dir, [str(successor_dir)]),
            index_completeness=AgentArtifactIndexCompletenessWire(
                complete_history=True,
                source_reconciled=True,
            ),
        )
        monkeypatch.setattr(
            _host_completion_history,
            "query_agent_artifact_index",
            lambda *_a, **_k: stopped_scan,
        )
        stopped = host_completion.lookup("worker")
        assert stopped is not None
        assert stopped.verdict == "unknown"

        # Dead/reaped PID without stopped_at must stay unknown.
        _write_project_turn(
            projects_dir,
            timestamp="20261219083000",
            name="worker--1",
            pid=proc.pid,
            agent_session="worker",
        )
        live_again_scan = replace(
            scan_agent_artifact_dirs(projects_dir, [str(successor_dir)]),
            index_completeness=AgentArtifactIndexCompletenessWire(
                complete_history=True,
                source_reconciled=True,
            ),
        )
        monkeypatch.setattr(
            _host_completion_history,
            "query_agent_artifact_index",
            lambda *_a, **_k: live_again_scan,
        )
    finally:
        proc.terminate()
        proc.wait(timeout=5)

    dead = host_completion.lookup("worker")
    assert dead is not None
    assert dead.verdict == "unknown"
