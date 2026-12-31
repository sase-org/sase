"""The registry and the wipe catalog read one complete scan of name sources."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import json
import os
from pathlib import Path
import time
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.names import (
    NameCollisionError,
    claim_registered_name,
    get_reserved_agent_names,
    is_name_reserved,
    load_name_registry,
    lookup_registered_name,
    rebuild_name_registry,
    release_planned_registered_name,
    reserve_registered_name,
    reserved_spellings_of,
    wipe_agent_name_for_reuse,
)
from sase.agent.names import _registry, _registry_sources, _registry_store, _wipe_scan
from sase.agent.names._registry_owners import scanned_owners_of, without_gone_owners
from sase.agent.names._registry_scan import later_sources_are_covered
from sase.agent.names._registry_scan_payloads import NAME_SOURCE_FIELDS
from sase.agent.names._registry_sources import (
    ArtifactSource,
    BundleSource,
    NameSources,
    NameSourcesIncompleteError,
)
from sase.core import agent_name_sources
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from tests._agent_name_wipe_helpers import make_wipe_artifact, make_wipe_bundle

_IMPORT_V2 = {
    "source_owner": {"username": "alice", "machine_name": "zeus"},
    "canonical_global_name": "alice.zeus.remote",
    "imported_snapshot_digest": "abc",
}


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    identity = AgentIdentitySnapshot(
        AgentOwnerIdentity("alice", "athena"), ("athena", "zeus")
    )
    monkeypatch.setattr(
        AgentIdentitySnapshot, "current", classmethod(lambda _cls: identity)
    )
    _registry.reset_name_registry_caches_for_tests()


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _make_varied_archive(home: Path) -> None:
    """Sessions, retries, clans, imports, collisions, and damaged files."""
    make_wipe_artifact(home, "20260701010101", "plain", done=True)
    make_wipe_artifact(home, "20260701010102", "plain", project="other")
    root = make_wipe_artifact(
        home,
        "20260701010103",
        "s--plan",
        done=True,
        done_name="s--code",
        day_sharded=True,
        meta={"agent_session": "s", "workflow_name": "s"},
    )
    make_wipe_artifact(
        home,
        "20260701010104",
        "s--code",
        meta={"agent_family": "s", "parent_timestamp": root.name},
    )
    make_wipe_artifact(
        home,
        "20260701010105",
        "c.one",
        meta={"agent_clan": "c", "agent_clan_generation": "g"},
    )
    make_wipe_artifact(
        home,
        "20260701010106",
        "p",
        meta={"agent_family": "p-clan", "agent_family_parallel": True},
    )
    make_wipe_artifact(home, "20260701010107", "remote", meta=_IMPORT_V2)
    make_wipe_artifact(
        home, "20260701010108", "old", meta={"imported_from_machine": "hera"}
    )
    make_wipe_artifact(
        home, "20260701010109", "1.again", meta={"retried_as_timestamp": "r-ts"}
    )
    runs = home / ".sase/projects/proj/artifacts/ace-run"
    # Python accepts NaN, which the core cannot decode.
    _write(runs / "20260701010110/agent_meta.json", '{"name": "nan", "x": NaN}')
    _write(runs / "20260701010111/agent_meta.json", '{"name": "torn')
    _write(runs / "20260701010112/agent_meta.json", '["not", "an", "object"]')
    # An empty object counts as missing for the origin, an unrelated one does not.
    _write(runs / "20260701010113/agent_meta.json", "{}")
    _write(
        runs / "20260701010113/done.json", json.dumps({"name": "done", **_IMPORT_V2})
    )
    _write(runs / "20260701010114/agent_meta.json", '{"model": "x"}')
    _write(
        runs / "20260701010114/done.json", json.dumps({"name": "local", **_IMPORT_V2})
    )
    (runs / "20260701010115").mkdir()
    make_wipe_bundle(home, "20260701010101", "plain")
    make_wipe_bundle(
        home,
        "20260701010120",
        "s--gate",
        agent_session="s",
        project_file="/x/proj/proj.sase",
        parent_timestamp=root.name,
        retry_of_timestamp="r-ts",
    )
    bundles = home / ".sase/dismissed_bundles"
    _write(bundles / "202605/deep/bundle.json", '{"agent_name": "nested"}')
    _write(bundles / "202605/torn.json", "{")
    _write(home / ".sase/dismissed_agents.json", '[["run", "x", "20260701010105"]]')


def _derive() -> tuple[dict[str, Any], _wipe_scan.WipeCatalog]:
    sources = _registry_sources.scan_name_sources()
    entries = _registry._collect_rebuild_source_entries(
        AgentIdentitySnapshot.current(), sources
    )
    return dict(entries), _wipe_scan.load_wipe_catalog()


def test_cold_and_warm_scans_derive_what_direct_reads_do(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_varied_archive(tmp_path)
    time.sleep(2.1)  # sase-test-wait: lets the files get old enough to be cached
    cold_sources = _registry_sources.scan_name_sources()
    warm_sources = _registry_sources.scan_name_sources()
    assert cold_sources.reused_files == 0
    # Only the two files that the core cannot decode are looked at again.
    assert warm_sources.parsed_files == 3
    warm = _derive()

    real_scan = agent_name_sources.scan_agent_name_sources

    def direct(request: Any) -> Any:
        scan = real_scan(request)
        for source in _registry_sources._files(scan):
            if source["status"] == "object":
                source["status"] = "unparsed"
        return scan

    monkeypatch.setattr(agent_name_sources, "scan_agent_name_sources", direct)
    direct_result = _derive()

    assert warm == direct_result
    entries = warm[0]
    assert {"plain", "s", "s--plan", "s--code", "s--gate", "c", "c.one"} <= set(entries)
    assert {"p-clan", "zeus.remote", "hera.old", "1", "nan", "nested"} <= set(entries)
    assert "torn" not in entries
    assert len(entries["plain"]["collision_owners"]) == 2
    assert entries["c.one"]["state"] == "dismissed"
    assert entries["zeus.done"]["origin"] == "import_v2"
    assert entries["local"]["origin"] == "local"
    # Every single source is accounted for, so an unchanged archive stays fresh.
    assert later_sources_are_covered(
        entries, AgentIdentitySnapshot.current(), scanned_at_ns=0
    )


def _derive_entries(sources: NameSources) -> dict[str, Any]:
    identity = AgentIdentitySnapshot.current()
    return dict(_registry._collect_rebuild_source_entries(identity, sources))


def test_leaving_out_removed_agents_gives_what_a_new_scan_does(tmp_path: Path) -> None:
    _make_varied_archive(tmp_path)
    # More shared names: a third session turn, and prefixes with several owners.
    session: dict[str, object] = {"agent_session": "s", "workflow_name": "s"}
    make_wipe_artifact(tmp_path, "20260701010130", "s--tail", meta=session)
    make_wipe_artifact(tmp_path, "20260701010131", "1.more")
    make_wipe_artifact(tmp_path, "20260701010132", "c.two", meta={"agent_clan": "c"})
    make_wipe_bundle(tmp_path, "20260701010133", "plain")
    sources = _registry_sources.scan_name_sources()
    entries = _derive_entries(sources)
    identity = AgentIdentitySnapshot.current()
    paths = [
        *(Path(source.path) for source in sources.artifacts),
        *(Path(bundle.path) for bundle in sources.bundles),
    ]
    session_turns = [
        Path(source.path)
        for source in sources.artifacts
        if (source.meta or {}).get("workflow_name") == "s"
    ]
    assert len(session_turns) >= 2
    refused = []

    for removed in (*([path] for path in paths), session_turns, paths[:4], paths[2:9]):
        for path in removed:
            path.rename(tmp_path / f"away-{path.name}")
        result = without_gone_owners(entries, sources, identity)
        if result is None:
            refused.append(removed)
        else:
            rescanned = _derive_entries(_registry_sources.scan_name_sources())
            assert result == rescanned, removed
        for path in removed:
            (tmp_path / f"away-{path.name}").rename(path)

    # Only a removed import needs a new scan, and most removals are not one.
    assert 0 < len(refused) < len(paths) / 3


def test_every_name_has_the_owner_that_a_rebuild_gives_it(tmp_path: Path) -> None:
    _make_varied_archive(tmp_path)
    make_wipe_artifact(tmp_path, "20260701010131", "1.more")
    make_wipe_artifact(tmp_path, "20260701010134", "athena.qualified.1")
    runs = tmp_path / ".sase/projects/proj/artifacts/ace-run"
    # A launch reserved these. One of them has an agent by now.
    reserve_registered_name("planned", runs / "20260701010140")
    reserve_registered_name("started", runs / "20260701010141")
    make_wipe_artifact(tmp_path, "20260701010141", "started")
    sources = _registry_sources.scan_name_sources()
    stored = rebuild_name_registry()["entries"]
    names = {*stored, "alice.athena.plain", "athena.plain", "qualified", "free", "pla"}

    expected = {
        name: owner for name in names if (owner := lookup_registered_name(name))
    }

    assert {"planned", "started", "s", "c", "zeus", "1", "plain"} <= expected.keys()
    assert not {"free", "pla"} & expected.keys()
    assert scanned_owners_of(names, sources) == expected
    # A name gets the same answer when nobody asks about the others.
    for name in names:
        alone = scanned_owners_of({name}, sources)
        assert alone == ({name: expected[name]} if name in expected else {}), name


def test_a_claim_without_metadata_has_an_owner_until_its_folder_names_another(
    tmp_path: Path,
) -> None:
    run = tmp_path / ".sase/projects/proj/artifacts/ace-run/20260701010101"
    run.mkdir(parents=True)
    claim_registered_name("early", run)

    owners = scanned_owners_of({"early"}, _registry_sources.scan_name_sources())
    assert owners["early"]["artifacts_dir"] == str(run)

    # A wipe of the old name must not reach the agent that is there now.
    _write(run / "agent_meta.json", '{"name": "renamed"}')
    sources = _registry_sources.scan_name_sources()
    assert scanned_owners_of({"early", "renamed"}, sources).keys() == {"renamed"}


class _RecordingPayload(dict[str, Any]):
    """A payload that remembers which fields were read from it."""

    def __init__(self, seen: set[str], **fields: Any) -> None:
        super().__init__(fields)
        self._seen = seen

    def get(self, key: str, default: Any = None) -> Any:
        self._seen.add(key)
        return super().get(key, default)

    def __getitem__(self, key: str) -> Any:
        self._seen.add(key)
        return super().__getitem__(key)

    def __contains__(self, key: object) -> bool:
        self._seen.add(str(key))
        return super().__contains__(key)


@pytest.mark.parametrize(
    "fields",
    [
        {"name": "a", "workflow_name": "b", "agent_name": "a"},
        {"name": "a", "agent_session": "s"},
        {"name": "a", "agent_family": "s", "agent_family_parallel": True},
        {"name": "a", "agent_clan": "c", **_IMPORT_V2},
        {"name": "a", "imported_from_machine": "hera", "imported_digest": "d"},
    ],
)
def test_every_field_that_is_read_is_requested(fields: dict[str, Any]) -> None:
    seen: set[str] = set()
    sources = NameSources(
        artifacts=(
            ArtifactSource(
                "proj",
                "ace-run",
                "/x/run",
                _RecordingPayload(seen, **fields),
                _RecordingPayload(seen, **fields),
            ),
        ),
        bundles=(BundleSource("/x/b.json", _RecordingPayload(seen, **fields)),),
        dismissed_suffixes=frozenset(),
        signature=None,
    )
    identity = AgentIdentitySnapshot.current()
    _registry._collect_rebuild_source_entries(identity, sources)
    _wipe_scan._scan_artifacts(identity, sources)
    _wipe_scan._scan_bundles(identity, sources)
    assert {"name", "agent_session", "retried_as_timestamp", "raw_suffix"} <= seen
    assert seen <= set(NAME_SOURCE_FIELDS)


@contextmanager
def _rebuilds() -> Iterator[list[None]]:
    calls: list[None] = []
    real = _registry.rebuild_name_registry

    def tracked(**kwargs: Any) -> dict[str, Any]:
        calls.append(None)
        return real(**kwargs)

    with patch.object(_registry, "rebuild_name_registry", tracked):
        yield calls


def test_only_a_changed_name_field_makes_the_registry_stale(tmp_path: Path) -> None:
    run = make_wipe_artifact(tmp_path, "20260701010101", "foo")
    nested = _write(
        tmp_path / ".sase/dismissed_bundles/202605/deep/bundle.json",
        '{"agent_name": "old"}',
    )
    rebuild_name_registry()
    meta = {"name": "foo", "workflow_name": "foo", "pid": 1, "status": "busy"}
    with _rebuilds() as rebuilds:
        _write(run / "agent_meta.json", json.dumps(meta))
        _write(run / "done.json", '{"outcome": "completed"}')
        (run.parent / "20260701010102").mkdir()
        assert get_reserved_agent_names() == {"foo", "old", "zeus"}
        assert not rebuilds

        _write(run / "agent_meta.json", json.dumps({**meta, "name": "renamed"}))
        assert {"foo", "renamed"} <= get_reserved_agent_names()
        assert len(rebuilds) == 1

        _write(nested, '{"agent_name": "new"}')
        assert "new" in get_reserved_agent_names()
        assert not is_name_reserved("old")
        assert len(rebuilds) == 2


def test_an_owner_that_appears_before_the_commit_is_included(tmp_path: Path) -> None:
    make_wipe_artifact(tmp_path, "20260701010101", "foo")
    real_lock = _registry._registry_mutation_lock
    late: list[Path] = []

    def lock() -> Any:
        if not late:
            late.append(make_wipe_artifact(tmp_path, "20260701010102", "late"))
        return real_lock()

    with patch.object(_registry, "_registry_mutation_lock", lock):
        assert "late" in rebuild_name_registry()["entries"]


def test_busy_agents_do_not_make_a_rebuild_start_over(tmp_path: Path) -> None:
    run = make_wipe_artifact(tmp_path, "20260701010101", "foo")
    real_scan = _registry._scan_name_sources
    scans: list[None] = []

    def scan() -> NameSources:
        sources = real_scan()
        scans.append(None)
        meta = {"name": "foo", "workflow_name": "foo", "beat": "x" * len(scans)}
        _write(run / "agent_meta.json", json.dumps(meta))
        return sources

    with patch.object(_registry, "_scan_name_sources", scan):
        rebuild_name_registry()
    assert len(scans) == 1
    with _rebuilds() as rebuilds:
        assert "foo" in get_reserved_agent_names()
    assert not rebuilds


def test_a_second_owner_of_a_known_name_is_noticed(tmp_path: Path) -> None:
    make_wipe_artifact(tmp_path, "20260701010101", "foo")
    rebuild_name_registry()
    second = make_wipe_artifact(tmp_path, "20260701010102", "foo")
    owners = json.dumps(lookup_registered_name("foo"))
    assert str(second) in owners


def test_taking_a_plan_back_does_not_free_a_name_in_use(tmp_path: Path) -> None:
    run = tmp_path / ".sase/projects/proj/artifacts/ace-run/20260701010101"
    reserve_registered_name("foo", run)
    make_wipe_artifact(tmp_path, run.name, "foo")
    # This proof sees the new owner next to the reservation for the same name.
    assert is_name_reserved("foo")
    release_planned_registered_name("foo", run)
    assert is_name_reserved("foo")


def test_a_claim_does_not_sign_a_source_it_never_scanned(tmp_path: Path) -> None:
    owner = make_wipe_artifact(tmp_path, "20260701010101", "foo")
    rebuild_name_registry()
    real_write = _registry._write_registry

    def write(path: Path, data: dict[str, Any]) -> None:
        make_wipe_artifact(tmp_path, "20260701010102", "late")
        real_write(path, data)

    with patch.object(_registry, "_write_registry", write):
        claim_registered_name("claimed", owner)
    assert "late" not in _registry._read_registry(_registry._registry_path())["entries"]
    with pytest.raises(NameCollisionError):
        reserve_registered_name("late", tmp_path / "new")


def test_sources_that_never_settle_end_in_the_locked_rebuild(tmp_path: Path) -> None:
    make_wipe_artifact(tmp_path, "20260701010101", "foo")
    with patch.object(_registry, "_scan_is_current", return_value=False):
        data = rebuild_name_registry()
    assert "foo" in data["entries"]
    # The stamp dates the last scan, so a later owner is still noticed.
    make_wipe_artifact(tmp_path, "20260701010102", "late")
    assert "late" in get_reserved_agent_names()


def test_a_rebuild_by_another_process_is_adopted(tmp_path: Path) -> None:
    make_wipe_artifact(tmp_path, "20260701010101", "foo")
    real_collect = _registry._collect_rebuild_source_entries
    real_write = _registry._write_registry
    writes: list[Path] = []
    nested: list[None] = []

    def collect(*args: Any) -> Any:
        if not nested:
            nested.append(None)
            rebuild_name_registry()
        return real_collect(*args)

    def write(path: Path, data: dict[str, Any]) -> None:
        writes.append(path)
        real_write(path, data)

    with (
        patch.object(_registry, "_collect_rebuild_source_entries", collect),
        patch.object(_registry, "_write_registry", write),
    ):
        assert "foo" in rebuild_name_registry()["entries"]
    assert len(writes) == 1


def test_registry_is_one_compact_line(tmp_path: Path) -> None:
    make_wipe_artifact(tmp_path, "20260701010101", "foo")
    rebuild_name_registry()
    text = _registry_store.registry_path().read_text(encoding="utf-8")
    assert text.count("\n") == 1 and ": " not in text


def _dangling(path: Path) -> None:
    """Make *path* exist without being readable, also for root."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(path.parent / "nowhere")


@pytest.mark.parametrize("source", ["artifact", "bundle"])
def test_an_unreadable_source_refuses_free_names_and_wipes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    monkeypatch.setattr(_registry_sources, "_SCAN_RETRY_DELAY_SECONDS", 0)
    owner = make_wipe_artifact(tmp_path, "20260701010101", "foo", done=True)
    planned = tmp_path / "planned"
    reserve_registered_name("mine", planned)
    before = _registry_store.registry_path().read_bytes()
    _dangling(
        owner.parent / "20260701010102/agent_meta.json"
        if source == "artifact"
        else tmp_path / ".sase/dismissed_bundles/202605/x.json"
    )

    refused: list[Callable[[], object]] = [
        rebuild_name_registry,
        load_name_registry_without_memo,
        get_reserved_agent_names,
        lambda: is_name_reserved("free"),
        lambda: lookup_registered_name("free"),
        lambda: reserved_spellings_of(["free"]),
        lambda: reserve_registered_name("free", planned),
        lambda: wipe_agent_name_for_reuse("foo"),
    ]
    for ask in refused:
        with pytest.raises(NameSourcesIncompleteError, match="could not be read"):
            ask()
    # A name that is known as taken stays taken, and nothing was removed.
    assert is_name_reserved("foo") and lookup_registered_name("mine") is not None
    assert owner.is_dir()
    assert _registry_store.registry_path().read_bytes() == before
    # Taking back an own reservation needs no proof.
    release_planned_registered_name("mine", planned)
    assert not (
        {"mine"}
        & set(json.loads(_registry_store.registry_path().read_text())["entries"])
    )


def load_name_registry_without_memo() -> dict[str, Any]:
    return load_name_registry(trust_stale_proof_memo=False)


def test_a_transient_read_failure_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_registry_sources, "_SCAN_RETRY_DELAY_SECONDS", 0)
    make_wipe_artifact(tmp_path, "20260701010101", "foo")
    real_scan = agent_name_sources.scan_agent_name_sources
    attempts: list[None] = []

    def flaky(request: Any) -> Any:
        scan = real_scan(request)
        attempts.append(None)
        if len(attempts) == 1:
            scan["walk_errors"] = ["/x: went away"]
        return scan

    monkeypatch.setattr(agent_name_sources, "scan_agent_name_sources", flaky)
    assert "foo" in rebuild_name_registry()["entries"]
    assert len(attempts) == 2


def test_an_undecodable_file_that_changes_is_scanned_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(_registry_sources, "_SCAN_RETRY_DELAY_SECONDS", 0)
    run = make_wipe_artifact(tmp_path, "20260701010101", "foo")
    meta = _write(run / "agent_meta.json", '{"name": "before", "x": NaN}')
    real_scan = agent_name_sources.scan_agent_name_sources
    scans: list[None] = []

    def scan(request: Any) -> Any:
        result = real_scan(request)
        if not scans:
            replacement = _write(run / "new", '{"name": "after", "x": NaN}')
            os.replace(replacement, meta)
        scans.append(None)
        return result

    monkeypatch.setattr(agent_name_sources, "scan_agent_name_sources", scan)
    entries = rebuild_name_registry()["entries"]
    assert "after" in entries and "before" not in entries
