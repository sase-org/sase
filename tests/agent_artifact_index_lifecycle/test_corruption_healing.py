from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

import sase.core.agent_artifact_index_lifecycle as lifecycle
from sase.ace.dismissed_agents import add_dismissed_agents
from sase.core.agent_artifact_index_lifecycle import (
    DismissedProjectionSyncReport,
    _quarantine_corrupt_index,
)

from .helpers import DismissalStores, forbid, identity

A, B = "20260501010101", "20260501020202"

_ENTRY_POINTS: dict[str, Callable[[DismissalStores], DismissedProjectionSyncReport]] = {
    "full": lambda stores: stores.full_sync(),
    "small": lambda stores: stores.cleanup(identity("a", A)),
}
_ALL_ENTRY_POINTS = {
    **_ENTRY_POINTS,
    "maintenance": lambda stores: lifecycle.maintain_agent_artifact_index_active_tier(
        index_path=stores.index
    ),
}


def _seed(stores: DismissalStores) -> None:
    stores.add_artifact("a", A)
    stores.add_artifact("b", B)
    add_dismissed_agents({identity("a", A)})
    stores.build_index()


@pytest.mark.parametrize("entry_point", _ALL_ENTRY_POINTS)
def test_corrupt_index_quarantined_rebuilt_and_resynced(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch, entry_point: str
) -> None:
    """A malformed index is quarantined, rebuilt, force-synced, and reported."""
    _seed(stores)
    for path in stores.root.glob("agent_artifact_index.sqlite*"):
        path.unlink()
    stores.index.write_bytes(b"this is not a sqlite database " * 64)
    stale = stores.root / "agent_artifact_index.sqlite.corrupt-20200101T000000Z"
    stale.write_bytes(b"older corrupt copy")

    report = _ALL_ENTRY_POINTS[entry_point](stores)

    assert report.synced and report.changed and report.healed
    assert report.quarantined_path is not None
    assert report.quarantined_path.read_bytes().startswith(b"this is not")
    assert list(stores.root.glob("*.corrupt-*")) == [report.quarantined_path]
    assert stores.visible() == {B}

    # The healed index must satisfy the fast path on the next sync; the pre-fix
    # failure mode was a full rescan on every launch.
    forbid(monkeypatch, "verify_dismissed_bundle_source")
    second = stores.full_sync()
    assert second.synced and not second.changed and not second.healed


@pytest.mark.parametrize("entry_point", _ENTRY_POINTS)
@pytest.mark.parametrize("operation", ["state", "sync", "update"])
def test_transient_lock_errors_do_not_quarantine(
    stores: DismissalStores,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    entry_point: str,
) -> None:
    """Lock/busy errors fail the sync quietly without touching the index."""
    _seed(stores)
    original = lifecycle.update_agent_artifact_index_dismissals
    refused: list[object] = []

    def busy(index: Path, request: dict[str, object]) -> object:
        if request["operation"] == operation:
            refused.append(operation)
            raise RuntimeError("database is locked")
        return original(index, request)

    monkeypatch.setattr(lifecycle, "update_agent_artifact_index_dismissals", busy)
    forbid(monkeypatch, "rebuild_agent_artifact_index")

    report = _ENTRY_POINTS[entry_point](stores)

    assert report.synced is (not refused)
    assert bool(refused) is not (entry_point == "full" and operation == "update")
    assert not report.healed
    assert stores.index.is_file()
    assert list(stores.root.glob("*.corrupt-*")) == []


def test_quarantine_race_loser_skips(tmp_path: Path) -> None:
    """When another process already renamed the index, the heal is skipped."""
    assert _quarantine_corrupt_index(tmp_path / "missing.sqlite") is None


def test_quarantine_renames_sqlite_sidecars(tmp_path: Path) -> None:
    """Corrupt-index quarantine preserves WAL sidecars with the corrupt copy."""
    index = tmp_path / "agent_artifact_index.sqlite"
    index.write_bytes(b"bad db")
    wal = Path(f"{index}-wal")
    shm = Path(f"{index}-shm")
    wal.write_bytes(b"wal")
    shm.write_bytes(b"shm")

    quarantined = _quarantine_corrupt_index(index)

    assert quarantined is not None
    assert quarantined.read_bytes() == b"bad db"
    assert Path(f"{quarantined}-wal").read_bytes() == b"wal"
    assert Path(f"{quarantined}-shm").read_bytes() == b"shm"
    assert not wal.exists()
    assert not shm.exists()
