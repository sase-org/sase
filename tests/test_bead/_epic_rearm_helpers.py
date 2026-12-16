"""Fixture helpers for epic re-arm fact, guard, and launch tests.

Slots are written as real agent artifact dirs under a patched SASE home, so
fact collection reads them through the same agent owner view that bead work
uses. The current boot is pinned to :data:`BOOT_NOW`; a runner recorded with
:data:`BOOT_OLD` reads as dead with a previous boot.
"""

from __future__ import annotations

import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from sase.bead.project import BeadProject

PROJECT = "alpha"
BOOT_NOW = "boot-now"
BOOT_OLD = "boot-old"
STARTED = "2026-12-15T12:00:00+00:00"
STARTED_EPOCH = datetime.fromisoformat(STARTED).timestamp()


def pin_boot(monkeypatch: pytest.MonkeyPatch, boot_id: str = BOOT_NOW) -> None:
    """Pin the current kernel boot ID for liveness and the guard alike."""
    monkeypatch.setattr("sase.core.process_identity.current_boot_id", lambda: boot_id)


def route_home(monkeypatch: pytest.MonkeyPatch, project_dir: Path) -> Path:
    """Point the SASE home at a fresh dir under *project_dir* and return it."""
    home = project_dir / "home"
    home.mkdir(exist_ok=True)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("SASE_HOME", str(home / ".sase"))
    return home


def route_store(
    monkeypatch: pytest.MonkeyPatch,
    project_dir: Path,
    *,
    project: str = PROJECT,
) -> Path:
    """Resolve *project*'s canonical bead store to *project_dir*'s store."""
    with BeadProject(project_dir) as bead_project:
        beads_dir = Path(bead_project.beads_dir)

    def canonical(name: str) -> Path | None:
        return beads_dir if name == project else None

    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_beads_dir_for_project", canonical
    )
    monkeypatch.setattr("sase.bead.zombie.canonical_beads_dir_for_project", canonical)
    return beads_dir


def live_identity() -> str:
    """Return this test process's identity token under the pinned boot."""
    from sase.core.process_identity import process_identity_token

    return process_identity_token(os.getpid())


def write_slot(
    home: Path,
    name: str,
    *,
    epic_id: str,
    phase_bead_id: str | None = None,
    project: str = PROJECT,
    suffix: str | None = None,
    waiting: bool = True,
    alive: bool = False,
    boot: str = BOOT_OLD,
    stopped: bool = False,
    kill_intent: bool = False,
    done: bool = False,
    source_machine: str | None = None,
    booted_at: str | None = STARTED,
    extra_meta: dict[str, Any] | None = None,
) -> Path:
    """Write one epic clan agent artifact dir and return it.

    ``alive`` records this process with its real identity; otherwise the
    runner is this pid under a foreign identity from *boot*, which reads as
    dead.
    """
    artifact_dir = (
        home
        / ".sase"
        / "projects"
        / project
        / "artifacts"
        / "ace-run"
        / (suffix or f"slot-{name}")
    )
    artifact_dir.mkdir(parents=True)
    meta: dict[str, Any] = {
        "name": name,
        "pid": os.getpid(),
        "model": "test",
        "process_identity": live_identity() if alive else f"{boot}:1",
        "epic_bead_id": epic_id,
        "agent_clan": epic_id,
        "clan_tribe": "epic",
        "cl_name": project,
        "bead_id": phase_bead_id or epic_id,
    }
    if phase_bead_id is not None:
        meta["phase_bead_id"] = phase_bead_id
    if booted_at is not None:
        meta["booted_at"] = booted_at
    if stopped:
        meta["stopped_at"] = "2026-12-15T12:30:00+00:00"
    if source_machine is not None:
        meta["source_machine"] = source_machine
    meta.update(extra_meta or {})
    (artifact_dir / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if waiting:
        (artifact_dir / "waiting.json").write_text(
            json.dumps({"waiting_for": ["upstream"]}), encoding="utf-8"
        )
    if kill_intent:
        from sase.agent._user_kill_intent import user_kill_intent_path

        user_kill_intent_path(artifact_dir).write_text(
            json.dumps({"mode": "kill"}), encoding="utf-8"
        )
    if done:
        (artifact_dir / "done.json").write_text(
            json.dumps({"outcome": "completed"}), encoding="utf-8"
        )
    return artifact_dir


def land_name(epic_id: str) -> str:
    return f"{epic_id}.land"
