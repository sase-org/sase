"""Tests for boot-time plugin entry-point snapshots."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import logging
from typing import Any

import pytest

from sase.plugins import entry_point_snapshot as snapshot_mod
from sase.plugins.entry_point_snapshot import (
    _SnapshotEntryPoint,
    record_entry_point_snapshot,
    resilient_entry_points,
)


@dataclass
class FakeEntryPoint:
    """Minimal ``EntryPoint`` surface used by the snapshot helper."""

    name: str
    value: str = "pkg:plugin"
    module: str = "pkg"
    obj: object = None
    error: Exception | None = None

    def load(self) -> object:
        if self.error is not None:
            raise self.error
        return self.obj


def _reset_snapshots_state() -> None:
    snapshot_mod._SNAPSHOTS.clear()
    snapshot_mod._WARNED_GROUPS.clear()


@pytest.fixture(autouse=True)
def _reset_snapshots() -> Iterator[None]:
    _reset_snapshots_state()
    yield
    _reset_snapshots_state()


def _install_live(
    monkeypatch: pytest.MonkeyPatch,
    groups: dict[str, list[FakeEntryPoint]],
) -> list[int]:
    """Serve *groups* from ``entry_points``; *scans* counts each listing."""
    scans: list[int] = []

    def fake_entry_points(*, group: str | None = None, **_kwargs: Any) -> list[Any]:
        scans.append(1)
        return list(groups.get(group or "", []))

    monkeypatch.setattr(
        snapshot_mod.importlib.metadata, "entry_points", fake_entry_points
    )
    return scans


def _install_invalidate(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls: list[int] = []

    def fake_invalidate() -> None:
        calls.append(1)

    monkeypatch.setattr(snapshot_mod.importlib, "invalidate_caches", fake_invalidate)
    return calls


def test_healthy_live_returns_live_objects_without_invalidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boot_a, boot_b = object(), object()
    live_a, live_b = object(), object()
    _install_live(
        monkeypatch,
        {
            "sase_vcs": [
                FakeEntryPoint(name="bare_git", obj=boot_a),
                FakeEntryPoint(name="github", obj=boot_b),
            ]
        },
    )
    assert record_entry_point_snapshot("sase_vcs") == 2

    _install_live(
        monkeypatch,
        {
            "sase_vcs": [
                FakeEntryPoint(name="bare_git", obj=live_a),
                FakeEntryPoint(name="github", obj=live_b),
            ]
        },
    )
    invalidate = _install_invalidate(monkeypatch)

    result = resilient_entry_points("sase_vcs")
    assert [ep.name for ep in result] == ["bare_git", "github"]
    assert [ep.load() for ep in result] == [live_a, live_b]
    assert invalidate == []


def test_recovers_after_one_invalidate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    boot_a, boot_b = object(), object()
    recovered_a, recovered_b = object(), object()
    _install_live(
        monkeypatch,
        {
            "sase_vcs": [
                FakeEntryPoint(name="bare_git", obj=boot_a),
                FakeEntryPoint(name="github", obj=boot_b),
            ]
        },
    )
    record_entry_point_snapshot("sase_vcs")

    scans = {"n": 0}

    def fake_entry_points(*, group: str | None = None, **_kwargs: Any) -> list[Any]:
        del group
        scans["n"] += 1
        if scans["n"] == 1:
            return [FakeEntryPoint(name="bare_git", obj=object())]
        return [
            FakeEntryPoint(name="bare_git", obj=recovered_a),
            FakeEntryPoint(name="github", obj=recovered_b),
        ]

    monkeypatch.setattr(
        snapshot_mod.importlib.metadata, "entry_points", fake_entry_points
    )
    invalidate = _install_invalidate(monkeypatch)

    result = resilient_entry_points("sase_vcs")
    assert invalidate == [1]
    assert scans["n"] == 2
    assert [ep.name for ep in result] == ["bare_git", "github"]
    assert [ep.load() for ep in result] == [recovered_a, recovered_b]


def test_degraded_returns_snapshot_plus_live_only_and_warns_once(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    boot_git, boot_github = object(), object()
    extra = object()
    _install_live(
        monkeypatch,
        {
            "sase_vcs": [
                FakeEntryPoint(name="bare_git", obj=boot_git),
                FakeEntryPoint(name="github", obj=boot_github),
            ]
        },
    )
    record_entry_point_snapshot("sase_vcs")

    _install_live(
        monkeypatch,
        {"sase_vcs": [FakeEntryPoint(name="later", obj=extra)]},
    )
    invalidate = _install_invalidate(monkeypatch)

    with caplog.at_level(logging.WARNING, logger="sase.plugins.entry_point_snapshot"):
        first = resilient_entry_points("sase_vcs")
        second = resilient_entry_points("sase_vcs")

    assert invalidate == [1, 1]
    assert [ep.name for ep in first] == ["bare_git", "github", "later"]
    assert first[0].load() is boot_git
    assert first[1].load() is boot_github
    assert first[2].load() is extra
    assert isinstance(first[0], _SnapshotEntryPoint)
    assert [ep.name for ep in second] == ["bare_git", "github", "later"]
    warnings = [rec for rec in caplog.records if rec.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "bare_git" in warnings[0].message
    assert "github" in warnings[0].message
    assert "booted with" in warnings[0].message


def test_no_snapshot_missing_expect_rescans_without_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live = [FakeEntryPoint(name="other", obj=object())]
    scans = {"n": 0}

    def fake_entry_points(*, group: str | None = None, **_kwargs: Any) -> list[Any]:
        del group
        scans["n"] += 1
        return list(live)

    monkeypatch.setattr(
        snapshot_mod.importlib.metadata, "entry_points", fake_entry_points
    )
    invalidate = _install_invalidate(monkeypatch)

    result = resilient_entry_points("sase_vcs", expect="github")
    assert invalidate == [1]
    assert scans["n"] == 2
    assert [ep.name for ep in result] == ["other"]
    assert all(not isinstance(ep, _SnapshotEntryPoint) for ep in result)


def test_recording_is_first_wins_and_skips_load_errors(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    kept = object()
    _install_live(
        monkeypatch,
        {
            "sase_vcs": [
                FakeEntryPoint(name="github", obj=kept),
                FakeEntryPoint(
                    name="broken", obj=None, error=RuntimeError("cannot load")
                ),
            ]
        },
    )
    with caplog.at_level(logging.DEBUG, logger="sase.plugins.entry_point_snapshot"):
        assert record_entry_point_snapshot("sase_vcs") == 1
    assert "broken" in caplog.text

    later = object()
    _install_live(
        monkeypatch,
        {"sase_vcs": [FakeEntryPoint(name="later", obj=later)]},
    )
    assert record_entry_point_snapshot("sase_vcs") == 1
    snap = snapshot_mod._SNAPSHOTS["sase_vcs"]
    assert [ep.name for ep in snap] == ["github"]
    assert snap[0].load() is kept
