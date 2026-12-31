"""What a rebuild does when somebody else writes the registry during its scan."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import shutil
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.names import (
    _registry,
    get_reserved_agent_names,
    lookup_registered_name,
    rebuild_name_registry,
    reserve_registered_name,
)
from sase.agent.names._registry_release import NameRelease
from sase.agent.names._registry_sources import NameSources
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from tests._agent_name_wipe_helpers import make_wipe_artifact

FOO, BAR = "20260701010101", "20260701010102"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    owner = AgentIdentitySnapshot(AgentOwnerIdentity("alice", "athena"), ("athena",))
    monkeypatch.setattr(
        AgentIdentitySnapshot, "current", classmethod(lambda _cls: owner)
    )
    _registry.reset_name_registry_caches_for_tests()


def _runs(home: Path) -> Path:
    return home / ".sase/projects/proj/artifacts/ace-run"


def _stored() -> dict[str, Any]:
    path = _registry._registry_path()
    return json.loads(path.read_text(encoding="utf-8"))["entries"]


def _during_first_scan(action: Callable[[], object], scans: list[None]) -> Any:
    """Run *action* after the first scan has read everything."""
    real = _registry._scan_name_sources

    def scan() -> NameSources:
        sources = real()
        scans.append(None)
        if len(scans) == 1:
            action()
        return sources

    return patch.object(_registry, "_scan_name_sources", scan)


def _release(name: str, *dirs: Path) -> NameRelease:
    return NameRelease(names=frozenset({name}), artifact_dirs=frozenset(dirs))


def test_a_reservation_during_the_scan_does_not_start_a_release_over(
    tmp_path: Path,
) -> None:
    old = make_wipe_artifact(tmp_path, FOO, "foo")
    rebuild_name_registry()
    shutil.rmtree(old)
    scans: list[None] = []

    def reserve() -> None:
        # The other launch sees that foo's owner is gone and rebuilds by itself.
        with patch.object(_registry, "_scan_name_sources", real_scan):
            reserve_registered_name("other", _runs(tmp_path) / BAR)

    real_scan = _registry._scan_name_sources
    with _during_first_scan(reserve, scans):
        rebuild_name_registry(release=_release("foo", old))

    assert len(scans) == 1
    assert _stored().keys() == {"other"}


@pytest.mark.parametrize("others", [True, False])
def test_a_current_registry_still_loses_the_wiped_owner_s_reservation(
    tmp_path: Path, others: bool
) -> None:
    gone, kept = _runs(tmp_path) / FOO, _runs(tmp_path) / BAR
    if others:
        make_wipe_artifact(tmp_path, "20260701010103", "bystander")
    reserve_registered_name("foo", gone)
    scans: list[None] = []
    # Without others, the same reservation is written again.
    name, directory = ("bar", kept) if others else ("foo", gone)

    with _during_first_scan(lambda: reserve_registered_name(name, directory), scans):
        entries = rebuild_name_registry(release=_release("foo", gone))["entries"]

    assert len(scans) == 1
    expected = {"bar", "bystander"} if others else set()
    assert entries.keys() == _stored().keys() == expected


@pytest.mark.parametrize("shared", [False, True])
def test_a_freed_owner_does_not_take_the_name_back(
    tmp_path: Path, shared: bool
) -> None:
    old = make_wipe_artifact(tmp_path, FOO, "foo")
    new = _runs(tmp_path) / BAR
    session: dict[str, object] = {"agent_session": "s", "workflow_name": "s"}
    if shared:
        # The session passes to its next turn.
        (old / "agent_meta.json").write_text(
            json.dumps({"name": "foo", **session}), encoding="utf-8"
        )
        make_wipe_artifact(tmp_path, "20260701010105", "s--code", meta=session)
    rebuild_name_registry()
    scans: list[None] = []

    def free_and_reserve() -> None:
        shutil.rmtree(old)
        with patch.object(_registry, "_scan_name_sources", real_scan):
            reserve_registered_name("foo", new)
        # Outdate the registry, so that it cannot simply be adopted.
        path = _registry._registry_path()
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(json.dumps({**data, "scan_version": 0}), encoding="utf-8")

    real_scan = _registry._scan_name_sources
    with _during_first_scan(free_and_reserve, scans):
        rebuild_name_registry()

    assert len(scans) == 1
    assert _stored().keys() == ({"foo", "s", "s--code"} if shared else {"foo"})
    entry = lookup_registered_name("foo")
    assert entry is not None and entry["artifacts_dir"] == str(new)
    assert entry["reservation_kind"] == "planned"


def test_an_outdated_registry_is_replaced_by_a_scan_that_is_current(
    tmp_path: Path,
) -> None:
    make_wipe_artifact(tmp_path, FOO, "foo")
    planned = _runs(tmp_path) / BAR
    scans: list[None] = []

    def write_outdated() -> None:
        reserve_registered_name("mine", planned)
        path = _registry._registry_path()
        data = json.loads(path.read_text(encoding="utf-8"))
        del data["entries"]["foo"]
        path.write_text(json.dumps({**data, "scan_version": 0}), encoding="utf-8")

    real_scan = _registry._scan_name_sources

    def isolated() -> None:
        with patch.object(_registry, "_scan_name_sources", real_scan):
            write_outdated()

    with _during_first_scan(isolated, scans):
        rebuild_name_registry()

    assert len(scans) == 1
    assert _stored().keys() == {"foo", "mine"}
    assert get_reserved_agent_names() == {"foo", "mine"}
