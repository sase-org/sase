from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import shutil
from types import SimpleNamespace

import pytest

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync.io import AgentsSyncFormatError
from sase.agents_sync.v2_io import (
    apply_payload_atomic,
    apply_payload_batched_atomic,
)


def _batch_plan(
    batch_specs: tuple[tuple[tuple[str, ...], int], ...],
    *,
    budget_bytes: int,
    total_size_bytes: int,
) -> SimpleNamespace:
    return SimpleNamespace(
        schema_version=1,
        budget_bytes=budget_bytes,
        total_size_bytes=total_size_bytes,
        batches=tuple(
            SimpleNamespace(paths=paths, size_bytes=size) for paths, size in batch_specs
        ),
    )


def test_payload_apply_rolls_back_every_prior_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agents_sync import v2_io

    first = tmp_path / "a.txt"
    first.write_text("old", encoding="utf-8")
    real_write = v2_io.atomic_write_bytes
    calls = 0

    def fail_once(path: Path, payload: bytes) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected")
        real_write(path, payload)

    monkeypatch.setattr(v2_io, "atomic_write_bytes", fail_once)
    with pytest.raises(OSError, match="injected"):
        apply_payload_atomic(
            tmp_path,
            {"a.txt": b"new", "nested/b.txt": b"created"},
        )

    assert first.read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "nested" / "b.txt").exists()


def test_batched_payload_ignores_unchanged_bytes_when_planning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agents_sync import v2_io

    (tmp_path / "unchanged-a.txt").write_bytes(b"a" * 8)
    (tmp_path / "unchanged-b.txt").write_bytes(b"b" * 8)
    seen: list[tuple[tuple[str, int], ...]] = []

    def fake_plan(records, *, budget_bytes: int):  # type: ignore[no-untyped-def]
        materialized = tuple((record.path, record.size_bytes) for record in records)
        seen.append(materialized)
        return _batch_plan(
            tuple(((path,), size) for path, size in materialized),
            budget_bytes=budget_bytes,
            total_size_bytes=sum(size for _path, size in materialized),
        )

    monkeypatch.setattr(v2_io, "plan_agent_publication_batches", fake_plan)

    assert apply_payload_batched_atomic(
        tmp_path,
        {
            "unchanged-a.txt": b"a" * 8,
            "unchanged-b.txt": b"b" * 8,
            "changed.txt": b"c",
        },
        batch_budget_bytes=1,
    )

    assert seen == [(("changed.txt", 1),)]
    assert (tmp_path / "changed.txt").read_bytes() == b"c"


def test_batched_payload_applies_all_changed_payload_over_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agents_sync import v2_io

    planned: list[tuple[int, tuple[tuple[str, int], ...]]] = []

    def fake_plan(records, *, budget_bytes: int):  # type: ignore[no-untyped-def]
        materialized = tuple((record.path, record.size_bytes) for record in records)
        planned.append((budget_bytes, materialized))
        return _batch_plan(
            (
                (("a.txt", "b.txt"), 4),
                (("c.txt",), 2),
            ),
            budget_bytes=budget_bytes,
            total_size_bytes=sum(size for _path, size in materialized),
        )

    monkeypatch.setattr(v2_io, "plan_agent_publication_batches", fake_plan)

    assert apply_payload_batched_atomic(
        tmp_path,
        {"a.txt": b"aa", "b.txt": b"bb", "c.txt": b"cc"},
        batch_budget_bytes=4,
    )

    assert planned == [(4, (("a.txt", 2), ("b.txt", 2), ("c.txt", 2)))]
    assert (tmp_path / "a.txt").read_bytes() == b"aa"
    assert (tmp_path / "b.txt").read_bytes() == b"bb"
    assert (tmp_path / "c.txt").read_bytes() == b"cc"


def test_batched_payload_rolls_back_across_batches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agents_sync import v2_io

    first = tmp_path / "a.txt"
    first.write_text("old", encoding="utf-8")

    def fake_plan(records, *, budget_bytes: int):  # type: ignore[no-untyped-def]
        materialized = tuple(record.path for record in records)
        assert materialized == ("a.txt", "nested/b.txt")
        return _batch_plan(
            (
                (("a.txt",), 3),
                (("nested/b.txt",), 3),
            ),
            budget_bytes=budget_bytes,
            total_size_bytes=6,
        )

    real_write = v2_io.atomic_write_bytes
    calls = 0

    def fail_second_batch(path: Path, payload: bytes) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected")
        real_write(path, payload)

    monkeypatch.setattr(v2_io, "plan_agent_publication_batches", fake_plan)
    monkeypatch.setattr(v2_io, "atomic_write_bytes", fail_second_batch)

    with pytest.raises(OSError, match="injected"):
        apply_payload_batched_atomic(
            tmp_path,
            {"a.txt": b"new", "nested/b.txt": b"new"},
            batch_budget_bytes=3,
        )

    assert first.read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "nested" / "b.txt").exists()
    assert not tuple(tmp_path.glob(".sase-v2-stage-*"))
    assert not tuple(tmp_path.glob(".sase-v2-backup-*"))


def test_batched_payload_stage_failure_leaves_destinations_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agents_sync import v2_io

    first = tmp_path / "a.txt"
    first.write_text("old", encoding="utf-8")

    def fake_plan(records, *, budget_bytes: int):  # type: ignore[no-untyped-def]
        materialized = tuple(record.path for record in records)
        return _batch_plan(
            tuple(((path,), 3) for path in materialized),
            budget_bytes=budget_bytes,
            total_size_bytes=3 * len(materialized),
        )

    def fail_stage(_stage, _changed):  # type: ignore[no-untyped-def]
        raise OSError("staging failed")

    monkeypatch.setattr(v2_io, "plan_agent_publication_batches", fake_plan)
    monkeypatch.setattr(v2_io, "_stage_changed_payload", fail_stage)

    with pytest.raises(OSError, match="staging failed"):
        apply_payload_batched_atomic(
            tmp_path,
            {"a.txt": b"new", "nested/b.txt": b"new"},
            batch_budget_bytes=3,
        )

    assert first.read_text(encoding="utf-8") == "old"
    assert not (tmp_path / "nested" / "b.txt").exists()
    assert not tuple(tmp_path.glob(".sase-v2-stage-*"))
    assert not tuple(tmp_path.glob(".sase-v2-backup-*"))


def _apply_mode(
    batched: bool,
) -> Callable[..., bool]:
    if batched:
        return lambda repo, payload, deletions=(): apply_payload_batched_atomic(
            repo,
            payload,
            batch_budget_bytes=8,
            deletions=deletions,
        )
    return lambda repo, payload, deletions=(): apply_payload_atomic(
        repo,
        payload,
        deletions=deletions,
    )


def _hood_paths(
    user: str = "alice",
    machine: str = "athena",
    hood: str = "research",
) -> tuple[str, str]:
    base = f"users/{user}/machines/{machine}/hoods/{hood}"
    return f"{base}/snapshot.json", f"{base}/README.md"


def _seed_hood(
    repo: Path,
    *,
    hood: str = "research",
    snapshot_bytes: bytes = b'{"hood":"research"}\n',
    readme_bytes: bytes = b"# research\n",
) -> tuple[str, str]:
    snap_rel, readme_rel = _hood_paths(hood=hood)
    for rel, content in ((snap_rel, snapshot_bytes), (readme_rel, readme_bytes)):
        target = repo / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    return snap_rel, readme_rel


@pytest.mark.parametrize("batched", [False, True])
def test_deletion_only_prunes_empty_hood_dir_and_repeat_is_noop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    batched: bool,
) -> None:
    from sase.agents_sync import v2_io

    snap_rel, readme_rel = _seed_hood(tmp_path)
    hood_dir = (tmp_path / snap_rel).parent
    if batched:
        monkeypatch.setattr(
            v2_io,
            "plan_agent_publication_batches",
            lambda *_a, **_k: pytest.fail(
                "deletions must not be fed to the Rust write planner"
            ),
        )
    apply_fn = _apply_mode(batched)

    assert apply_fn(tmp_path, {}, (snap_rel, readme_rel)) is True
    assert not (tmp_path / snap_rel).exists()
    assert not (tmp_path / readme_rel).exists()
    assert not hood_dir.exists()
    assert hood_dir.parent.is_dir()
    assert apply_fn(tmp_path, {}, (snap_rel, readme_rel)) is False
    assert not tuple(tmp_path.glob(".sase-v2-stage-*"))
    assert not tuple(tmp_path.glob(".sase-v2-backup-*"))


@pytest.mark.parametrize("batched", [False, True])
def test_missing_deletion_paths_are_ignored_and_do_not_block_writes(
    tmp_path: Path,
    batched: bool,
) -> None:
    snap_rel, readme_rel = _hood_paths(hood="missing")
    apply_fn = _apply_mode(batched)

    assert apply_fn(tmp_path, {}, (snap_rel, readme_rel)) is False
    assert apply_fn(tmp_path, {"a.txt": b"aa"}, (snap_rel,)) is True
    assert (tmp_path / "a.txt").read_bytes() == b"aa"


@pytest.mark.parametrize("batched", [False, True])
def test_deletions_reject_unsafe_paths_symlinks_nonfiles_and_overlaps(
    tmp_path: Path,
    batched: bool,
) -> None:
    snap_rel, readme_rel = _seed_hood(tmp_path)
    apply_fn = _apply_mode(batched)
    (tmp_path / "keep.txt").write_bytes(b"keep")
    (tmp_path / "users/alice/machines/athena/manifest.json").write_bytes(b"{}")
    (tmp_path / "users/alice/machines/athena/hoods/research/extra.txt").write_bytes(
        b"extra"
    )
    outside = tmp_path.parent / f"{tmp_path.name}-outside.json"
    outside.write_bytes(b"outside")

    unsafe_candidates = [
        "../escape/snapshot.json",
        "./users/alice/machines/athena/hoods/research/snapshot.json",
        "users//alice/machines/athena/hoods/research/snapshot.json",
        "README.md",
        "keep.txt",
        "agents/alice.athena.research/README.md",
        "users/alice/machines/athena/manifest.json",
        "users/alice/machines/athena/hoods/research/extra.txt",
    ]
    for bad in unsafe_candidates:
        with pytest.raises(AgentsSyncFormatError):
            apply_fn(tmp_path, {"new.txt": b"new"}, (bad,))
        assert not (tmp_path / "new.txt").exists()

    # Non-file target (directory)
    dir_leaf = "users/alice/machines/athena/hoods/dirhood/snapshot.json"
    (tmp_path / dir_leaf).mkdir(parents=True)
    with pytest.raises(AgentsSyncFormatError, match="not a file"):
        apply_fn(tmp_path, {"new.txt": b"new"}, (dir_leaf,))

    # Non-directory parent
    file_parent = tmp_path / "users/alice/machines/athena/hoods/fileparent"
    file_parent.write_bytes(b"not a dir")
    with pytest.raises(AgentsSyncFormatError, match="not a directory"):
        apply_fn(
            tmp_path,
            {"new.txt": b"new"},
            ("users/alice/machines/athena/hoods/fileparent/snapshot.json",),
        )

    # Leaf symlink (including dangling) and parent symlink
    leaf_link = tmp_path / "users/alice/machines/athena/hoods/leaflink/snapshot.json"
    leaf_link.parent.mkdir(parents=True)
    leaf_link.symlink_to(outside)
    with pytest.raises(AgentsSyncFormatError, match="symlink"):
        apply_fn(
            tmp_path,
            {"new.txt": b"new"},
            ("users/alice/machines/athena/hoods/leaflink/snapshot.json",),
        )
    dangling = tmp_path / "users/alice/machines/athena/hoods/leaflink/README.md"
    dangling.symlink_to(tmp_path.parent / "does-not-exist")
    with pytest.raises(AgentsSyncFormatError, match="symlink"):
        apply_fn(
            tmp_path,
            {"new.txt": b"new"},
            ("users/alice/machines/athena/hoods/leaflink/README.md",),
        )
    parent_link = tmp_path / "users/alice/machines/athena/hoods/alias"
    parent_link.symlink_to(tmp_path / "users/alice/machines/athena/hoods/research")
    with pytest.raises(AgentsSyncFormatError, match="symlink"):
        apply_fn(
            tmp_path,
            {"new.txt": b"new"},
            ("users/alice/machines/athena/hoods/alias/snapshot.json",),
        )

    # Overlapping write destination (both changed and unchanged)
    existing_snap_bytes = (tmp_path / snap_rel).read_bytes()
    for write_bytes in (b'{"updated":true}\n', existing_snap_bytes):
        with pytest.raises(AgentsSyncFormatError, match="overlaps"):
            apply_fn(tmp_path, {snap_rel: write_bytes}, (snap_rel,))
        assert (tmp_path / snap_rel).read_bytes() == existing_snap_bytes

    assert (tmp_path / readme_rel).exists()
    assert not (tmp_path / "new.txt").exists()


@pytest.mark.parametrize("batched", [False, True])
def test_deletions_leave_nonempty_hood_directory_and_unrelated_files_intact(
    tmp_path: Path,
    batched: bool,
) -> None:
    snap_rel, readme_rel = _seed_hood(tmp_path)
    hood_dir = (tmp_path / snap_rel).parent
    extra = hood_dir / "keep.txt"
    nested = hood_dir / "sub" / "nested.txt"
    nested.parent.mkdir(parents=True)
    extra.write_bytes(b"keep")
    nested.write_bytes(b"nested")
    apply_fn = _apply_mode(batched)

    assert apply_fn(tmp_path, {}, (snap_rel, readme_rel)) is True
    assert not (tmp_path / snap_rel).exists()
    assert not (tmp_path / readme_rel).exists()
    assert hood_dir.is_dir()
    assert extra.read_bytes() == b"keep"
    assert nested.read_bytes() == b"nested"


@pytest.mark.parametrize("batched", [False, True])
def test_backup_failure_leaves_tree_unmutated_and_cleans_scratch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    batched: bool,
) -> None:
    snap_rel, readme_rel = _seed_hood(
        tmp_path, snapshot_bytes=b"snap-orig", readme_bytes=b"readme-orig"
    )
    existing_write = tmp_path / "a.txt"
    existing_write.write_bytes(b"a-orig")
    real_copy2 = shutil.copy2
    copies = 0

    def fail_second_copy(src: Path, dst: Path) -> Path:
        nonlocal copies
        copies += 1
        if copies == 2:
            raise OSError("backup failed")
        return real_copy2(src, dst)

    monkeypatch.setattr(shutil, "copy2", fail_second_copy)
    apply_fn = _apply_mode(batched)

    with pytest.raises(OSError, match="backup failed"):
        apply_fn(
            tmp_path, {"a.txt": b"a-new", "b.txt": b"b-new"}, (snap_rel, readme_rel)
        )

    assert (tmp_path / snap_rel).read_bytes() == b"snap-orig"
    assert (tmp_path / readme_rel).read_bytes() == b"readme-orig"
    assert existing_write.read_bytes() == b"a-orig"
    assert not (tmp_path / "b.txt").exists()
    assert not tuple(tmp_path.glob(".sase-v2-stage-*"))
    assert not tuple(tmp_path.glob(".sase-v2-backup-*"))


@pytest.mark.parametrize("batched", [False, True])
def test_failure_on_second_unlink_restores_first_deletion_byte_for_byte(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    batched: bool,
) -> None:
    snap_rel, readme_rel = _seed_hood(
        tmp_path, snapshot_bytes=b"snap-orig", readme_bytes=b"readme-orig"
    )
    existing_write = tmp_path / "a.txt"
    existing_write.write_bytes(b"a-orig")
    real_unlink = Path.unlink

    def fail_snapshot_unlink(self: Path, missing_ok: bool = False) -> None:
        if self == tmp_path / snap_rel:
            raise OSError("unlink refused")
        real_unlink(self, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", fail_snapshot_unlink)
    apply_fn = _apply_mode(batched)

    with pytest.raises(OSError, match="unlink refused"):
        apply_fn(
            tmp_path, {"a.txt": b"a-new", "b.txt": b"b-new"}, (snap_rel, readme_rel)
        )

    assert (tmp_path / readme_rel).read_bytes() == b"readme-orig"
    assert (tmp_path / snap_rel).read_bytes() == b"snap-orig"
    assert existing_write.read_bytes() == b"a-orig"
    assert not (tmp_path / "b.txt").exists()
    assert not tuple(tmp_path.glob(".sase-v2-stage-*"))
    assert not tuple(tmp_path.glob(".sase-v2-backup-*"))


@pytest.mark.parametrize("batched", [False, True])
@pytest.mark.parametrize(
    "injected",
    [OSError("later batch failed"), PublicationDrainTimedOut("timed out")],
)
def test_failure_after_deletions_in_later_batch_restores_everything(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    batched: bool,
    injected: BaseException,
) -> None:
    from sase.agents_sync import v2_io

    snap_rel, readme_rel = _seed_hood(
        tmp_path, snapshot_bytes=b"snap-orig", readme_bytes=b"readme-orig"
    )
    first = tmp_path / "a.txt"
    first.write_bytes(b"old-a")
    if batched:

        def fake_plan(records, *, budget_bytes: int):  # type: ignore[no-untyped-def]
            materialized = tuple(record.path for record in records)
            assert materialized == ("a.txt", "nested/b.txt")
            return _batch_plan(
                ((("a.txt",), 5), (("nested/b.txt",), 5)),
                budget_bytes=budget_bytes,
                total_size_bytes=10,
            )

        monkeypatch.setattr(v2_io, "plan_agent_publication_batches", fake_plan)

    real_write = v2_io.atomic_write_bytes
    calls = 0

    def fail_on_second_write(path: Path, payload: bytes) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise injected
        real_write(path, payload)

    monkeypatch.setattr(v2_io, "atomic_write_bytes", fail_on_second_write)
    apply_fn = _apply_mode(batched)

    with pytest.raises(type(injected)):
        apply_fn(
            tmp_path,
            {"a.txt": b"new-a", "nested/b.txt": b"new-b"},
            (snap_rel, readme_rel),
        )

    assert (tmp_path / snap_rel).read_bytes() == b"snap-orig"
    assert (tmp_path / readme_rel).read_bytes() == b"readme-orig"
    assert first.read_bytes() == b"old-a"
    assert not (tmp_path / "nested" / "b.txt").exists()
    assert not tuple(tmp_path.glob(".sase-v2-stage-*"))
    assert not tuple(tmp_path.glob(".sase-v2-backup-*"))


def test_batched_apply_preserves_batch_order_and_cleanup_diagnostics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agents_sync import v2_io

    snap_rel, readme_rel = _seed_hood(
        tmp_path, snapshot_bytes=b"snap", readme_bytes=b"rm"
    )
    written: list[str] = []
    real_write = v2_io.atomic_write_bytes

    def record_write(path: Path, payload: bytes) -> None:
        written.append(path.relative_to(tmp_path).as_posix())
        if len(written) == 3:
            raise OSError("batch-2 boom")
        real_write(path, payload)

    def fake_plan(records, *, budget_bytes: int):  # type: ignore[no-untyped-def]
        assert tuple(record.path for record in records) == ("a.txt", "b.txt", "c.txt")
        return _batch_plan(
            ((("a.txt", "b.txt"), 2), (("c.txt",), 1)),
            budget_bytes=budget_bytes,
            total_size_bytes=3,
        )

    monkeypatch.setattr(v2_io, "plan_agent_publication_batches", fake_plan)
    monkeypatch.setattr(v2_io, "atomic_write_bytes", record_write)
    monkeypatch.setattr(
        v2_io,
        "_cleanup_transaction_dirs",
        lambda _paths: ("scratch cleanup failed",),
    )

    with pytest.raises(
        RuntimeError, match="cleanup was incomplete: scratch cleanup failed"
    ):
        apply_payload_batched_atomic(
            tmp_path,
            {"a.txt": b"a", "b.txt": b"b", "c.txt": b"c"},
            batch_budget_bytes=2,
            deletions=(snap_rel, readme_rel),
        )

    assert written[:3] == ["a.txt", "b.txt", "c.txt"]
    assert set(written[3:]) == {snap_rel, readme_rel}
    assert (tmp_path / snap_rel).read_bytes() == b"snap"
    assert (tmp_path / readme_rel).read_bytes() == b"rm"
    assert not (tmp_path / "a.txt").exists()
    assert not (tmp_path / "b.txt").exists()
    assert not (tmp_path / "c.txt").exists()


@pytest.mark.parametrize("batched", [False, True])
def test_timeout_after_real_deletion_restores_deleted_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    batched: bool,
) -> None:
    snap_rel, readme_rel = _seed_hood(
        tmp_path, snapshot_bytes=b"snapshot-before", readme_bytes=b"readme-before"
    )
    real_unlink = Path.unlink

    def unlink_then_timeout(self: Path, missing_ok: bool = False) -> None:
        real_unlink(self, missing_ok=missing_ok)
        if self == tmp_path / snap_rel:
            raise PublicationDrainTimedOut("interrupted after unlink")

    monkeypatch.setattr(Path, "unlink", unlink_then_timeout)

    with pytest.raises(PublicationDrainTimedOut, match="after unlink"):
        _apply_mode(batched)(tmp_path, {}, (snap_rel, readme_rel))

    assert (tmp_path / snap_rel).read_bytes() == b"snapshot-before"
    assert (tmp_path / readme_rel).read_bytes() == b"readme-before"
    assert not tuple(tmp_path.glob(".sase-v2-stage-*"))
    assert not tuple(tmp_path.glob(".sase-v2-backup-*"))


@pytest.mark.parametrize("batched", [False, True])
def test_timeout_after_later_real_write_restores_old_and_removes_new_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    batched: bool,
) -> None:
    from sase.agents_sync import v2_io

    existing = tmp_path / "existing.txt"
    existing.write_bytes(b"old")
    real_write = v2_io.atomic_write_bytes
    calls = 0

    def write_then_timeout(path: Path, payload: bytes) -> None:
        nonlocal calls
        calls += 1
        real_write(path, payload)
        if calls == 2:
            raise PublicationDrainTimedOut("interrupted after later write")

    monkeypatch.setattr(v2_io, "atomic_write_bytes", write_then_timeout)

    with pytest.raises(PublicationDrainTimedOut, match="later write"):
        _apply_mode(batched)(
            tmp_path,
            {"existing.txt": b"new", "nested/new.txt": b"created"},
        )

    assert existing.read_bytes() == b"old"
    assert not (tmp_path / "nested" / "new.txt").exists()
    assert not tuple(tmp_path.glob(".sase-v2-stage-*"))
    assert not tuple(tmp_path.glob(".sase-v2-backup-*"))


@pytest.mark.parametrize("batched", [False, True])
def test_backup_scratch_allocation_failure_cleans_stage_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    batched: bool,
) -> None:
    import tempfile

    from sase.agents_sync import v2_io

    real_mkdtemp = tempfile.mkdtemp
    calls = 0

    def fail_backup_scratch(*args, **kwargs):  # type: ignore[no-untyped-def]
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("backup scratch unavailable")
        return real_mkdtemp(*args, **kwargs)

    monkeypatch.setattr(v2_io.tempfile, "mkdtemp", fail_backup_scratch)

    with pytest.raises(OSError, match="backup scratch unavailable"):
        _apply_mode(batched)(tmp_path, {"new.txt": b"new"})

    assert not (tmp_path / "new.txt").exists()
    assert not tuple(tmp_path.glob(".sase-v2-stage-*"))
    assert not tuple(tmp_path.glob(".sase-v2-backup-*"))
