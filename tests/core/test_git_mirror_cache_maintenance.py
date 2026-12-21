from __future__ import annotations

import fcntl
import os
from pathlib import Path
from typing import Any

import pytest

from sase.core.disk_footprint_inventory_collect import _classified_report
from sase.core.disk_footprint_models import DiskFootprintRow
from sase.workspace_provider import git_mirror_cache_maintenance as maintenance


def _root(tmp_path: Path) -> Path:
    root = tmp_path / "cache"
    root.mkdir(mode=0o700)
    root.chmod(0o700)
    return root


def _mirror(root: Path, key: str = "v1/github/github.com/acme/widget") -> Path:
    mirror = root / f"{key}.git"
    mirror.mkdir(parents=True)
    (mirror / "objects").mkdir()
    (mirror / "objects" / "pack").mkdir()
    (mirror / "objects" / "pack" / "pack-test.pack").write_bytes(b"x" * 8192)
    (mirror / "sase-last-used").write_text("100\n", encoding="utf-8")
    return mirror


def _fake_binding(
    monkeypatch: pytest.MonkeyPatch, *, evict: bool
) -> list[dict[str, Any]]:
    requests: list[dict[str, Any]] = []

    def require(name: str) -> Any:
        if name == "git_object_sharing_policy_wire_schema_version":
            return lambda: 1
        if name == "decide_git_mirror_eviction":

            def decide(request: dict[str, Any]) -> dict[str, Any]:
                requests.append(request)
                decisions = []
                for item in request["entries"]:
                    should_evict = evict and item["contained"] and not item["busy"]
                    reason = (
                        "over_cap"
                        if should_evict
                        else (
                            "busy"
                            if item["busy"]
                            else ("uncontained" if not item["contained"] else "keep")
                        )
                    )
                    decisions.append(
                        {"key": item["key"], "evict": should_evict, "reason": reason}
                    )
                return {"schema_version": 1, "decisions": decisions}

            return decide
        raise AssertionError(f"unexpected binding {name}")

    monkeypatch.setattr(maintenance, "require_rust_binding", require)
    return requests


def test_measure_deduplicates_inodes_and_reports_hardlink_exclusive_bytes(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    mirror = _mirror(root)
    outside = tmp_path / "clone-pack"
    os.link(mirror / "objects" / "pack" / "pack-test.pack", outside)

    measurement = maintenance.measure_mirror_cache_root(root)

    assert len(measurement.entries) == 1
    entry = measurement.entries[0]
    pack_bytes = (mirror / "objects" / "pack" / "pack-test.pack").stat().st_blocks * 512
    assert entry.physical_bytes >= pack_bytes
    assert entry.exclusive_bytes < entry.physical_bytes
    assert measurement.physical_bytes == entry.physical_bytes


def test_disk_inventory_keeps_mirror_hardlink_exclusive_accounting(
    tmp_path: Path,
) -> None:
    root = _root(tmp_path)
    mirror = _mirror(root)
    os.link(mirror / "objects" / "pack" / "pack-test.pack", tmp_path / "clone-pack")
    measurement = maintenance.measure_mirror_cache_root(root)
    row = DiskFootprintRow(
        section="sase_home",
        name="git-mirrors/cache",
        path=str(root),
        size_bytes=measurement.physical_bytes,
        exclusive_size_bytes=measurement.exclusive_bytes,
        owner="git_mirror_cache",
        horizon="disposable cache",
        reclaim="sase disk reap --apply",
    )

    report = _classified_report(
        [row],
        generated_at="now",
        stray_scan_visited=0,
        stray_scan_truncated=False,
        scan_diagnostics=(),
    )

    assert report.rows[0].size_bytes == measurement.physical_bytes
    assert report.rows[0].exclusive_size_bytes == measurement.exclusive_bytes
    assert report.total_bytes == measurement.exclusive_bytes
    assert report.logical_total_bytes == measurement.physical_bytes


def test_reap_removes_only_the_locked_contained_mirror_and_keeps_live_clone_pack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _root(tmp_path)
    mirror = _mirror(root)
    (mirror / "packed-refs").write_bytes(b"r" * 8192)
    clone_pack = tmp_path / "clone-pack"
    os.link(mirror / "objects" / "pack" / "pack-test.pack", clone_pack)
    requests = _fake_binding(monkeypatch, evict=True)

    result = maintenance._reap_mirror_cache_root(
        root, apply=True, cap_bytes=1, idle_ttl_seconds=0
    )

    assert requests[0]["cap_bytes"] == 1
    assert result.removed == 1
    assert not mirror.exists()
    assert clone_pack.read_bytes() == b"x" * 8192
    assert 0 < result.reclaimed_bytes < result.physical_bytes
    assert result.entries[0]["reclaimed_bytes"] == result.reclaimed_bytes


def test_busy_key_is_held_and_reported_as_a_skip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _root(tmp_path)
    mirror = _mirror(root)
    key = "v1/github/github.com/acme/widget"
    lock_path = maintenance.lock_path_for_key(root, key)
    lock_path.parent.mkdir(parents=True)
    lock_handle = lock_path.open("a", encoding="utf-8")
    fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    _fake_binding(monkeypatch, evict=True)
    try:
        result = maintenance._reap_mirror_cache_root(
            root, apply=True, cap_bytes=1, idle_ttl_seconds=0
        )
    finally:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_UN)
        lock_handle.close()

    assert mirror.is_dir()
    assert result.removed == 0
    assert result.entries[0]["reclaimed_bytes"] == 0
    assert result.skip_reasons == (f"{key}: busy",)


def test_uncontained_symlink_mirror_is_never_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _root(tmp_path)
    outside = tmp_path / "outside.git"
    outside.mkdir()
    link = root / "v1" / "github" / "github.com" / "acme" / "widget.git"
    link.parent.mkdir(parents=True)
    link.symlink_to(outside, target_is_directory=True)
    _fake_binding(monkeypatch, evict=True)

    result = maintenance._reap_mirror_cache_root(
        root, apply=True, cap_bytes=1, idle_ttl_seconds=0
    )

    assert outside.is_dir()
    assert link.is_symlink()
    assert result.removed == 0
    assert result.skip_reasons == ("v1/github/github.com/acme/widget: uncontained",)


def test_real_core_binding_applies_idle_ttl_policy() -> None:
    pytest.importorskip("sase_core_rs")
    decisions = maintenance._decide_evictions(
        now=1000,
        cap_bytes=0,
        idle_ttl_seconds=100,
        available_bytes=None,
        target_available_bytes=None,
        entries=(
            maintenance._MirrorCacheEntry(
                key="v1/github/github.com/acme/widget",
                path=Path("/tmp/widget.git"),
                physical_bytes=100,
                exclusive_bytes=100,
                last_used=800,
                contained=True,
            ),
        ),
        root=Path("/tmp/mirror-cache"),
    )

    assert decisions == [
        {
            "key": "v1/github/github.com/acme/widget",
            "evict": True,
            "reason": "idle_ttl",
        }
    ]
