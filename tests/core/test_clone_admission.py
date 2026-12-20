"""The Rust floor decision and the host-wide boundary around publication."""

from __future__ import annotations

import multiprocessing
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.core import clone_admission as admission
from sase.core.clone_admission import CloneAdmissionError, admit_repo_clone
from sase.workspace_provider.store import WorkspaceStore


def _config(value: object) -> dict[str, object]:
    return {"workspace": {"repo_clone_min_free_bytes": value}}


def _open(target: Path, *, auto_clone: bool = False, role: str = "linked"):
    return admit_repo_clone(
        host_primary_dir=str(target.parent),
        workspace_num=12,
        repo_role=role,
        auto_clone=auto_clone,
        resolve_target=lambda: target,
        reusable=Path.is_dir,
    )


@pytest.fixture(autouse=True)
def _host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    monkeypatch.setattr(
        "sase.config.core.load_merged_config_for_local_path", lambda path: _config(12)
    )


@pytest.mark.parametrize("bad", [True, False, -1, 2**64, "0", 1.5, None, [], {}])
def test_invalid_host_floor_is_diagnosed(tmp_path: Path, bad: object) -> None:
    with pytest.raises(ValueError, match="workspace.repo_clone_min_free_bytes"):
        _ = WorkspaceStore(str(tmp_path), config=_config(bad)).repo_clone_min_free_bytes


@pytest.mark.parametrize("config", [{}, _config(0)])
def test_disabled_has_no_probes_or_lock(
    tmp_path: Path, config: dict[str, object]
) -> None:
    with (
        patch(
            "sase.config.core.load_merged_config_for_local_path", return_value=config
        ) as load,
        patch.object(admission, "statvfs", side_effect=AssertionError),
        patch.object(admission, "log_file_lock", side_effect=AssertionError),
        _open(tmp_path / "clone") as operation,
    ):
        assert operation is None
        load.assert_called_once_with(None)


def test_primary_automatic_and_reuse_stay_out_of_queue(tmp_path: Path) -> None:
    with (
        patch.object(admission, "statvfs", side_effect=AssertionError),
        patch.object(admission, "log_file_lock", side_effect=AssertionError),
    ):
        with _open(tmp_path / "missing", auto_clone=True) as automatic:
            assert automatic is None
        with _open(tmp_path / "missing", role="primary") as primary:
            assert primary is None
        with _open(tmp_path) as existing:
            assert existing and existing.reuse


@pytest.mark.parametrize("blocks", [2, 3, 4])
def test_available_fragments_at_nearest_ancestor(tmp_path: Path, blocks: int) -> None:
    target = tmp_path / "missing" / "nested" / "checkout"
    stats = SimpleNamespace(f_bavail=blocks, f_frsize=4, f_bfree=1000, f_bsize=4096)
    with patch.object(admission, "statvfs", return_value=stats) as probe:
        if blocks == 2:
            with pytest.raises(
                CloneAdmissionError, match="available 8 bytes.*required 12 bytes"
            ):
                with _open(target):
                    pytest.fail("below-floor clone admitted")
        else:
            with _open(target) as operation:
                assert operation and operation.floor_bytes == 12
        probe.assert_called_once_with(tmp_path)
    assert not target.parent.exists()


def test_every_filesystem_checked_and_errors_fail_closed(tmp_path: Path) -> None:
    target = tmp_path / "clone"
    store = tmp_path / "store-volume"
    store.mkdir()

    def probe(path: Path) -> SimpleNamespace:
        if path == store:
            raise PermissionError("cannot inspect volume")
        return SimpleNamespace(f_bavail=10, f_frsize=4)

    with (
        patch.object(admission, "statvfs", side_effect=probe),
        _open(target) as operation,
    ):
        assert operation
        with pytest.raises(
            CloneAdmissionError, match="store-volume.*cannot inspect volume.*12 bytes"
        ):
            operation.check(target, store / "objects")
        with pytest.raises(CloneAdmissionError, match="requires a reading"):
            operation.check()


def test_lock_timeout_is_actionable(tmp_path: Path) -> None:
    with (
        patch.object(admission, "log_file_lock", side_effect=TimeoutError("timed out")),
        pytest.raises(CloneAdmissionError, match="timed out.*Retry"),
        _open(tmp_path / "clone"),
    ):
        pytest.fail("lock failure allowed a clone")


def _contender(
    root: Path, second: bool, same: bool, started: Any, waiting: Any
) -> None:
    """Leave one slot until the first rename. Signal contention without sleeps."""
    import os

    from sase.main.repo_open_external import open_external_repo, ExternalRepoOpenError
    from sase.repo_inventory import RepoInventory
    from sase.workspace_provider import ExternalRepoCloneResult
    from tests.main.repo_handler_helpers import init_git_repo, project_context

    os.environ["SASE_HOME"] = str(root / "state")
    ctx = project_context(root)
    name = "other" if second and not same else "first"
    published = root / "demo/sase/repos/external/gh/org/first"
    lock = admission.log_file_lock

    def probe(_path: Path) -> SimpleNamespace:
        return SimpleNamespace(f_bavail=0 if published.is_dir() else 12, f_frsize=1)

    def contend(*args: Any, **kwargs: Any):
        if second:
            waiting.set()
        return lock(*args, **kwargs)

    def clone(_scheme: str, ref: str, dest: str) -> ExternalRepoCloneResult:
        assert not second
        init_git_repo(Path(dest))
        started.set()
        assert waiting.wait(30)
        return ExternalRepoCloneResult(
            canonical_name=f"gh:{ref}", dest_dir=dest, default_branch="main"
        )

    if second:
        assert started.wait(30)
    with (
        patch(
            "sase.config.core.load_merged_config_for_local_path",
            return_value=_config(12),
        ),
        patch.object(admission, "statvfs", side_effect=probe),
        patch.object(admission, "log_file_lock", side_effect=contend),
        patch("sase.main.repo_open_external.list_project_records", return_value=[]),
        patch("sase.main.repo_open_external.record_opened_external_repo"),
        patch(
            "sase.main.repo_open_external.get_external_repo_schemes",
            return_value={"gh"},
        ),
        patch("sase.main.repo_open_external.clone_external_repo", side_effect=clone),
    ):
        try:
            result = open_external_repo(
                f"gh:org/{name}",
                host_ctx=ctx,
                workspace_num=12,
                inventory=RepoInventory(()),
                reason="test",
                resolve_checkout=lambda *args, **kwargs: ctx.primary_workspace_dir,
            )
        except ExternalRepoOpenError as exc:
            assert second and not same and "available 0 bytes" in str(exc)
        else:
            assert not second or same
            assert Path(result.path) == published.resolve()


@pytest.mark.parametrize("same", [False, True])
def test_two_processes_recheck_last_slot_after_publication(
    tmp_path: Path, same: bool
) -> None:
    context = multiprocessing.get_context("spawn")
    started, waiting = context.Event(), context.Event()
    workers = [
        context.Process(
            target=_contender, args=(tmp_path, second, same, started, waiting)
        )
        for second in (False, True)
    ]
    for worker in workers:
        worker.start()
    try:
        for worker in workers:
            worker.join(60)
            assert worker.exitcode == 0
    finally:
        for worker in workers:
            if worker.is_alive():
                worker.terminate()
                worker.join(5)
    assert not (tmp_path / "demo/sase/repos/external/gh/org/other").exists()
