"""Exact-name reservation checks that never rebuild the whole registry."""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.names import (
    claim_registered_name,
    get_reserved_agent_names,
    rebuild_name_registry,
    reserve_registered_name,
    reserved_spellings_of,
)
from sase.agent.names import _registry, _registry_store
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from tests._agent_names_fixtures import make_agent


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    _registry.reset_name_registry_caches_for_tests()


def _without_rebuild(*names: str) -> set[str]:
    with patch.object(
        _registry, "rebuild_name_registry", side_effect=AssertionError("rebuilt")
    ):
        return reserved_spellings_of(names)


def _bundle(home: Path, name: str) -> Path:
    path = home / ".sase" / "dismissed_bundles" / "202605" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"agent_name": name}), encoding="utf-8")
    return path


def _age_sources() -> None:
    """Date the last scan well after every source written so far."""
    path = _registry_store.registry_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    data["scanned_at_ns"] += 10 * 1_000_000_000
    path.write_text(json.dumps(data), encoding="utf-8")


def test_stored_and_free_names(tmp_path: Path) -> None:
    make_agent(tmp_path, "proj", "20260701010101", "foo")
    rebuild_name_registry()
    assert _without_rebuild("foo", "bar") == {"foo"}


def test_claims_after_the_last_read_are_visible(tmp_path: Path) -> None:
    owner = make_agent(tmp_path, "proj", "20260701010101", "foo")
    rebuild_name_registry()
    assert _without_rebuild("bar", "baz") == set()
    claim_registered_name("bar", owner)
    reserve_registered_name("baz", tmp_path / "planned")
    assert _without_rebuild("bar", "baz") == {"bar", "baz"}


def test_sources_newer_than_the_registry_are_read(tmp_path: Path) -> None:
    make_agent(tmp_path, "proj", "20260701010101", "foo")
    rebuild_name_registry()
    make_agent(tmp_path, "proj", "20260701010102", "from-artifact")
    _bundle(tmp_path, "from-bundle")
    names = ("from-artifact", "from-bundle", "free")
    found = _without_rebuild(*names)
    assert found == {"from-artifact", "from-bundle"}
    assert found == get_reserved_agent_names() & set(names)


def test_a_source_that_no_scan_has_seen_is_read_however_old_it_is(
    tmp_path: Path,
) -> None:
    owner = make_agent(tmp_path, "proj", "20260701010101", "foo")
    rebuild_name_registry()
    real_write = _registry._write_registry

    def write(path: Path, data: dict[str, Any]) -> None:
        # It appears after the last proof, and a reservation scans nothing.
        make_agent(tmp_path, "proj", "20260701010102", "late")
        real_write(path, data)

    with patch.object(_registry, "_write_registry", write):
        claim_registered_name("claimed", owner)
    path = _registry_store.registry_path()
    hours_later = path.stat().st_mtime_ns + 7200 * 1_000_000_000
    os.utime(path, ns=(hours_later, hours_later))

    assert _without_rebuild("late", "free") == {"late"}


def test_unchanged_sources_are_never_parsed(tmp_path: Path) -> None:
    for index in range(5):
        make_agent(tmp_path, "proj", f"2026070101010{index}", f"foo{index}")
    _bundle(tmp_path, "old-bundle")
    rebuild_name_registry()
    _age_sources()
    # Dismissing any agent rewrites this file and makes the whole registry stale.
    (tmp_path / ".sase" / "dismissed_agents.json").write_text("[]", encoding="utf-8")
    with patch(
        "sase.agent.names._registry_scan_collectors.read_present_json_object",
        side_effect=AssertionError("parsed an unchanged source"),
    ):
        assert _without_rebuild("free") == set()


def test_entry_with_a_missing_owner_takes_the_full_proof(tmp_path: Path) -> None:
    owner = make_agent(tmp_path, "proj", "20260701010101", "foo")
    rebuild_name_registry()
    shutil.rmtree(owner)
    assert reserved_spellings_of(["foo"]) == set()


@pytest.mark.parametrize("damage", ["missing", "unreadable", "old-scan"])
def test_unusable_registry_takes_the_full_proof(tmp_path: Path, damage: str) -> None:
    make_agent(tmp_path, "proj", "20260701010101", "foo")
    rebuild_name_registry()
    _age_sources()
    path = _registry_store.registry_path()
    if damage == "missing":
        path.unlink()
    elif damage == "unreadable":
        path.write_text("{", encoding="utf-8")
    else:
        data = json.loads(path.read_text(encoding="utf-8"))
        path.write_text(
            json.dumps({**data, "scan_version": 0, "entries": {}}), encoding="utf-8"
        )
    assert reserved_spellings_of(["foo", "bar"]) == {"foo"}


def test_owned_spellings_match_and_foreign_ones_do_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    identity = AgentIdentitySnapshot(
        AgentOwnerIdentity("alice", "athena"), ("athena", "zeus")
    )
    monkeypatch.setattr(
        AgentIdentitySnapshot, "current", classmethod(lambda _cls: identity)
    )
    make_agent(tmp_path, "proj", "20260701010101", "athena.foo")
    rebuild_name_registry()
    assert _without_rebuild("foo") == {"athena.foo"}
    assert _without_rebuild("alice.athena.foo") == {"athena.foo"}
    assert _without_rebuild("zeus.foo") == set()
