"""What a wipe frees: its own owners' names and dismissals, and nothing newer."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
import shutil
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

import sase.core.agent_artifact_index_lifecycle as lifecycle
from sase.ace.dismissed_agents import add_dismissed_agents
from sase.agent.names import (
    _registry,
    _wipe,
    _wipe_dismissals,
    _wipe_execute,
    _wipe_scan,
    get_reserved_agent_names,
    lookup_registered_name,
    rebuild_name_registry,
    reserve_registered_name,
    wipe_agent_name_for_reuse,
)
from sase.agent.names._forced_reuse import (
    ForcedReuseCleanupError,
    wipe_force_reuse_owners,
)
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from tests._agent_name_wipe_helpers import make_wipe_artifact, make_wipe_bundle
from tests.agent_artifact_index_lifecycle.helpers import (
    DismissalStores,
    forbid,
    identity,
)

FOO, BAR = "20260701010101", "20260701010102"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    owner = AgentIdentitySnapshot(
        AgentOwnerIdentity("alice", "athena"), ("athena", "zeus")
    )
    monkeypatch.setattr(
        AgentIdentitySnapshot, "current", classmethod(lambda _cls: owner)
    )
    _registry.reset_name_registry_caches_for_tests()
    return tmp_path


def _after_removal(action: Callable[[], object]) -> Any:
    """Run *action* once, between the removal and the final rebuild."""
    real = _wipe_execute._dismiss_related_notifications
    pending = [action]

    def dismiss(*args: Any) -> int:
        if pending:
            pending.pop()()
        return real(*args)

    return patch.object(_wipe_execute, "_dismiss_related_notifications", dismiss)


def _reserve_elsewhere(name: str, artifact_dir: Path) -> None:
    """Reserve *name* like another process, which has nothing cached."""
    _registry.reset_name_registry_caches_for_tests()
    reserve_registered_name(name, artifact_dir)


def _planned_dir(home: Path, suffix: str = "20260801010101") -> Path:
    return home / ".sase/projects/proj/artifacts/ace-run" / suffix


def test_a_launch_that_takes_the_name_during_the_wipe_keeps_it(home: Path) -> None:
    old = make_wipe_artifact(home, FOO, "foo", done=True)
    new = _planned_dir(home)
    rebuild_name_registry()
    wipes: list[None] = []
    real_execute = _wipe.execute_wipe_plan

    def execute(plan: Any) -> Any:
        wipes.append(None)
        return real_execute(plan)

    with (
        _after_removal(lambda: _reserve_elsewhere("foo", new)),
        patch.object(_wipe, "execute_wipe_plan", execute),
        pytest.raises(ForcedReuseCleanupError, match="taken by a new agent"),
    ):
        wipe_force_reuse_owners(["foo"], allow_container_skip=False)

    assert not old.exists()
    assert len(wipes) == 1
    entry = lookup_registered_name("foo")
    assert entry is not None and entry["reservation_kind"] == "planned"
    assert entry["artifacts_dir"] == str(new)


def test_a_residual_retry_does_not_wipe_a_new_owner(home: Path) -> None:
    make_wipe_artifact(home, FOO, "foo", done=True)
    rebuild_name_registry()
    real_batch = _wipe.execute_wipe_plan
    new: list[Path] = []

    def execute(plan: Any) -> Any:
        # A late bundle of the old agent leaves a residual reservation. Before
        # the retry reads the name again, somebody else has taken it.
        make_wipe_bundle(home, FOO, "foo")
        result = real_batch(plan)
        new.append(make_wipe_artifact(home, BAR, "foo"))
        return result

    with (
        patch.object(_wipe, "execute_wipe_plan", execute),
        pytest.raises(ForcedReuseCleanupError, match="taken by a new agent"),
    ):
        wipe_force_reuse_owners(["foo"], allow_container_skip=False)

    assert len(new) == 1 and new[0].is_dir()


def test_wipe_releases_equivalent_spellings_of_its_own_reservation(home: Path) -> None:
    owner = make_wipe_artifact(home, FOO, "x", meta={"name": None})
    (owner / "agent_meta.json").write_text("{}", encoding="utf-8")
    reserve_registered_name("foo", owner)
    path = _registry._registry_path()
    data = json.loads(path.read_text(encoding="utf-8"))
    entry = data["entries"].pop("foo")
    data["entries"]["athena.foo"] = {**entry, "name": "athena.foo"}
    path.write_text(json.dumps(data), encoding="utf-8")

    result = wipe_agent_name_for_reuse("foo")

    assert result.errors == () and "foo" in result.registry_names_removed
    assert get_reserved_agent_names() == {"zeus"}


def test_wipe_keeps_another_launch_s_reservation_for_a_related_name(home: Path) -> None:
    root = make_wipe_artifact(home, FOO, "foo", done=True)
    child = make_wipe_artifact(
        home, BAR, "foo.child", done=True, meta={"parent_timestamp": root.name}
    )
    rebuild_name_registry()
    new = _planned_dir(home)

    with _after_removal(lambda: _reserve_elsewhere("foo.child", new)):
        result = wipe_agent_name_for_reuse("foo")

    assert not child.exists() and result.errors == ()
    assert result.registry_names_removed == ("foo",)
    assert result.registry_names_reassigned == ("foo.child",)
    entry = lookup_registered_name("foo.child")
    assert entry is not None and entry["artifacts_dir"] == str(new)


def test_a_failed_rebuild_frees_nothing(home: Path) -> None:
    make_wipe_artifact(home, FOO, "foo", done=True)
    rebuild_name_registry()
    with patch.object(
        _wipe_execute, "rebuild_name_registry", side_effect=RuntimeError("unreadable")
    ):
        result = wipe_agent_name_for_reuse("foo")
    assert result.registry_names_removed == ()
    assert result.errors == ("registry rebuild failed: unreadable",)


@pytest.fixture
def stores(home: Path) -> DismissalStores:
    """A healthy artifact index with one dismissed agent and one bundle-only one."""
    stores = DismissalStores(home / ".sase")
    for name, suffix in (("foo", FOO), ("bar", BAR)):
        stores.add_artifact(name, suffix)
        stores.add_bundle(name, suffix)
    stores.build_index()
    add_dismissed_agents({identity("foo", FOO)})
    assert stores.full_sync().synced
    assert stores.visible() == set() and stores.row_count() == 2
    rebuild_name_registry()
    return stores


def test_forced_reuse_reads_the_archive_once_and_verifies_no_bundle(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []
    for module, name in (
        (_wipe_scan, "load_wipe_catalog"),
        (_registry, "rebuild_name_registry"),
        (_wipe_execute, "rebuild_name_registry"),
    ):
        real = getattr(module, name)

        def tracked(
            *args: Any, _real: Any = real, _name: str = name, **kwargs: Any
        ) -> Any:
            calls.append(_name)
            return _real(*args, **kwargs)

        monkeypatch.setattr(module, name, tracked)
    forbid(monkeypatch, "verify_dismissed_bundle_source")
    forbid(monkeypatch, "read_dismissed_projection_inputs")
    forbid(monkeypatch, "terminalize_stale_active_agent_artifact_index_rows")

    wipe_force_reuse_owners(["foo"], allow_container_skip=False)

    assert calls.count("load_wipe_catalog") == 1
    assert 1 <= calls.count("rebuild_name_registry") <= 2
    assert "foo" not in get_reserved_agent_names()
    # The other agent is hidden by its bundle alone and must stay hidden.
    assert stores.row_count() == 1 and stores.visible() == set()


@pytest.mark.parametrize("failure", ["json", "bundle"])
def test_an_unproven_removal_goes_through_the_full_sync(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    def fail(*_args: object, **_kwargs: object) -> object:
        raise OSError("disk says no")

    if failure == "json":
        monkeypatch.setattr("sase.ace.dismissed_agents.remove_dismissed_agents", fail)
    else:
        real_unlink = Path.unlink

        def unlink(self: Path, *args: Any, **kwargs: Any) -> None:
            if "dismissed_bundles" in self.parts:
                fail()
            real_unlink(self, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", unlink)
    synced: list[bool] = []
    monkeypatch.setattr(
        lifecycle,
        "sync_dismissed_agent_artifact_index",
        lambda *, force: synced.append(force),
    )
    monkeypatch.setattr(
        lifecycle,
        "update_dismissed_agent_artifact_index",
        lambda **_kwargs: pytest.fail("not proven gone"),
    )

    result = wipe_agent_name_for_reuse("foo")

    assert synced == [True]
    assert any("disk says no" in error for error in result.errors)
    assert result.dismissed_index_entries_removed == (0 if failure == "json" else 1)


def test_an_agent_dismissed_again_during_the_wipe_stays_hidden(
    stores: DismissalStores,
) -> None:
    real = _wipe_dismissals._proven_gone

    def dismissed_again(*args: Any) -> Any:
        add_dismissed_agents({identity("foo", FOO)})
        return real(*args)

    with patch.object(_wipe_dismissals, "_proven_gone", dismissed_again):
        assert wipe_agent_name_for_reuse("foo").errors == ()
    assert stores.row_count() == 2
    assert lifecycle.sync_dismissed_agent_artifact_index(index_path=stores.index)
    assert stores.row_count() == 2


def test_a_session_relaunch_asks_only_for_its_own_names(home: Path) -> None:
    """Other relaunches keep outdating the registry while this one works."""
    session: dict[str, object] = {"agent_session": "s", "workflow_name": "s"}
    root = make_wipe_artifact(home, FOO, "s--plan", done=True, meta=session)
    code = make_wipe_artifact(
        home, BAR, "s--code", done=True, meta={**session, "parent_timestamp": FOO}
    )
    others = [
        make_wipe_artifact(home, f"2026070101020{index}", f"other-{index}")
        for index in range(2)
    ]
    rebuild_name_registry()
    real_catalog = _wipe_scan.load_wipe_catalog
    real_execute = _wipe.execute_wipe_plan
    scans: list[None] = []
    real_scan = _registry._scan_name_sources

    def catalog(*args: Any) -> Any:
        result = real_catalog(*args)
        shutil.rmtree(others[0])
        return result

    def execute(plan: Any) -> Any:
        result = real_execute(plan)
        shutil.rmtree(others[1])
        return result

    def scan() -> Any:
        scans.append(None)
        return real_scan()

    with (
        patch.object(_wipe_scan, "load_wipe_catalog", catalog),
        patch.object(_wipe, "execute_wipe_plan", execute),
        patch.object(_registry, "_scan_name_sources", scan),
        patch(
            "sase.agent.names.find_agent_session",
            lambda name: _session(name, "s--plan", "s--code"),
        ),
    ):
        wipe_force_reuse_owners(["s"], allow_container_skip=False)

    assert not root.exists() and not code.exists()
    # Only the rebuild that releases the names.
    assert len(scans) == 1
    assert get_reserved_agent_names() == {"zeus"}


def _session(name: str, *members: str) -> Any:
    return SimpleNamespace(
        base_name=name, members=[SimpleNamespace(name=member) for member in members]
    )
