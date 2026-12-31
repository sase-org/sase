"""Relaunches in separate processes neither lose nor hand out a name twice."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import pytest

from sase.agent.names import (
    _registry,
    load_name_registry,
    rebuild_name_registry,
)
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from tests._agent_name_wipe_helpers import make_wipe_artifact, make_wipe_bundle

_REPO_ROOT = Path(__file__).resolve().parents[1]
_TARGETS = ("alpha", "beta", "gamma", "delta")


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    owner = AgentIdentitySnapshot(AgentOwnerIdentity("alice", "athena"), ("athena",))
    monkeypatch.setattr(
        AgentIdentitySnapshot, "current", classmethod(lambda _cls: owner)
    )
    _registry.reset_name_registry_caches_for_tests()
    config = tmp_path / ".config/sase"
    config.mkdir(parents=True)
    (config / "sase_athena.yml").write_text(
        "id:\n  username: alice\n  machine_name: athena\n", encoding="utf-8"
    )
    (tmp_path / ".sase").mkdir()
    (tmp_path / ".sase/machine_name").write_text("athena\n", encoding="utf-8")
    return tmp_path


def _runs(home: Path) -> Path:
    return home / ".sase/projects/proj/artifacts/ace-run"


def _start(home: Path, action: str, **spec: Any) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [
            sys.executable,
            "-m",
            "tests._relaunch_race_worker",
            json.dumps({"action": action, "runs": str(_runs(home)), **spec}),
        ],
        cwd=_REPO_ROOT,
        env={**os.environ, "HOME": str(home), "SASE_HOME": str(home / ".sase")},
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )


def _finish(processes: list[subprocess.Popen[str]]) -> list[dict[str, Any]]:
    try:
        outputs = [process.communicate(timeout=120) for process in processes]
    finally:
        for process in processes:
            process.kill()
    for process, (_out, err) in zip(processes, outputs, strict=True):
        assert process.returncode == 0, err
    return [json.loads(out.splitlines()[-1]) for out, _err in outputs]


def _owners(entry: dict[str, Any]) -> list[str]:
    others = entry.get("collision_owners") or []
    return [entry["artifacts_dir"], *(owner.get("artifacts_dir") for owner in others)]


@pytest.mark.parametrize("force_fallback", [False, True])
def test_concurrent_relaunches_keep_every_name(
    home: Path, force_fallback: bool
) -> None:
    old = []
    for index, name in enumerate(_TARGETS):
        suffix = f"2026070101010{index}"
        # A kill leaves an unfinished artifact folder and a dismissed bundle.
        old.append(make_wipe_artifact(home, suffix, name))
        old.append(make_wipe_bundle(home, suffix, name))
    make_wipe_artifact(home, "20260701020000", "bystander", done=True)
    rebuild_name_registry()

    overlapped = [str(home / f"overlapped-{name}") for name in _TARGETS]
    new_dirs = {
        name: str(_runs(home) / f"2026080101010{index}")
        for index, name in enumerate(_TARGETS)
    }
    *relaunches, noise = _finish(
        [
            *(
                _start(
                    home,
                    "relaunch",
                    name=name,
                    new_dir=new_dirs[name],
                    overlapped=marker,
                    outdated_scans=3,
                    force_fallback=force_fallback,
                )
                for name, marker in zip(_TARGETS, overlapped, strict=True)
            ),
            _start(home, "noise", overlapped=overlapped),
        ]
    )

    assert not any(path.exists() for path in old)
    if force_fallback:
        assert all(result["fallbacks"] for result in relaunches)
    assert len(noise["names"]) >= 3
    _registry.reset_name_registry_caches_for_tests()
    # First what the race left behind, then what a complete new read says.
    for registry in (load_name_registry(), rebuild_name_registry()):
        entries = registry["entries"]
        assert {"bystander", *noise["names"]} <= entries.keys()
        for name in _TARGETS:
            assert _owners(entries[name]) == [new_dirs[name]]
            assert entries[name]["reservation_kind"] == "claimed"
        for name in noise["names"]:
            assert len(_owners(entries[name])) == 1


def test_only_one_of_two_racing_claims_gets_the_name(home: Path) -> None:
    make_wipe_artifact(home, "20260701020000", "bystander", done=True)
    rebuild_name_registry()
    start = home / "start"
    dirs = [str(_runs(home) / f"2026080101010{index}") for index in range(2)]
    ready = [home / f"ready-{index}" for index in range(2)]
    processes = [
        _start(
            home,
            "claim",
            name="prize",
            new_dir=path,
            ready=str(marker),
            start=str(start),
        )
        for path, marker in zip(dirs, ready, strict=True)
    ]
    deadline = time.monotonic() + 60
    while not all(marker.exists() for marker in ready):
        assert time.monotonic() < deadline, "the claims never got ready"
        time.sleep(0.01)  # sase-test-wait: polls for both processes to be ready
    start.touch()

    results = _finish(processes)

    assert sorted(result["won"] for result in results) == [False, True]
    winner = dirs[[result["won"] for result in results].index(True)]
    _registry.reset_name_registry_caches_for_tests()
    for registry in (load_name_registry(), rebuild_name_registry()):
        entries = registry["entries"]
        assert _owners(entries["prize"]) == [winner]
        assert "bystander" in entries
