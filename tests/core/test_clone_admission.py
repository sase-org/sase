"""The Rust floor decision and lock-free on-demand preflight."""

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
def test_disabled_has_no_probes(tmp_path: Path, config: dict[str, object]) -> None:
    with (
        patch(
            "sase.config.core.load_merged_config_for_local_path", return_value=config
        ) as load,
        patch.object(admission, "statvfs", side_effect=AssertionError),
    ):
        operation = _open(tmp_path / "clone")
        assert operation and not operation.reuse and not operation.floor_bytes
        load.assert_called_once_with(None)


def test_primary_automatic_and_reuse_need_no_probe(tmp_path: Path) -> None:
    with patch.object(admission, "statvfs", side_effect=AssertionError):
        assert _open(tmp_path / "missing", auto_clone=True) is None
        assert _open(tmp_path / "missing", role="primary") is None
        existing = _open(tmp_path)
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
                _open(target)
        else:
            operation = _open(target)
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

    with patch.object(admission, "statvfs", side_effect=probe):
        operation = _open(target)
        assert operation
        with pytest.raises(
            CloneAdmissionError, match="store-volume.*cannot inspect volume.*12 bytes"
        ):
            operation.check(target, store / "objects")
        with pytest.raises(CloneAdmissionError, match="requires a reading"):
            operation.check()


def _contender(
    root: Path, second: bool, same: bool, started: Any, waiting: Any
) -> None:
    """Both writers must enter their private stages before either publishes."""
    import os

    from sase.main.repo_open_external import open_external_repo
    from sase.repo_inventory import RepoInventory
    from sase.workspace_provider import ExternalRepoCloneResult
    from tests.main.repo_handler_helpers import (
        init_git_repo,
        project_context,
        set_git_origin,
    )

    os.environ["SASE_HOME"] = str(root / "state")
    ctx = project_context(root)
    name = "other" if second and not same else "first"
    published = root / "demo/sase/repos/external/gh/org" / name

    def clone(_scheme: str, ref: str, dest: str) -> ExternalRepoCloneResult:
        init_git_repo(Path(dest))
        set_git_origin(Path(dest), f"git@github.com:{ref}.git")
        (waiting if second else started).set()
        assert (started if second else waiting).wait(20)
        return ExternalRepoCloneResult(
            canonical_name=f"gh:{ref}", dest_dir=dest, default_branch="main"
        )

    with (
        patch(
            "sase.config.core.load_merged_config_for_local_path",
            return_value=_config(12),
        ),
        patch.object(
            admission, "statvfs", return_value=SimpleNamespace(f_bavail=12, f_frsize=1)
        ),
        patch("sase.main.repo_open_external.list_project_records", return_value=[]),
        patch("sase.main.repo_open_external.record_opened_external_repo"),
        patch(
            "sase.main.repo_open_external.get_external_repo_schemes",
            return_value={"gh"},
        ),
        patch("sase.main.repo_open_external.clone_external_repo", side_effect=clone),
    ):
        result = open_external_repo(
            f"gh:org/{name}",
            host_ctx=ctx,
            workspace_num=12,
            inventory=RepoInventory(()),
            reason="test",
            resolve_checkout=lambda *args, **kwargs: ctx.primary_workspace_dir,
        )
        assert Path(result.path) == published.resolve()


@pytest.mark.parametrize("same", [False, True])
def test_two_processes_can_clone_without_a_host_lock(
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
    root = tmp_path / "demo/sase/repos/external/gh/org"
    assert {entry.name for entry in root.iterdir()} == (
        {"first"} if same else {"first", "other"}
    )
