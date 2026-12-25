"""Sidecar and research repo clone admission tests."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from sase.core import clone_admission
from sase.linked_repos import opened_linked_repo_records
from sase.repo_inventory import RepoCloneRecord, RepoInventory
from sase.repo_open_log import read_repo_open_events
from sase.sdd._store_clone_transaction import CLONE_STAGE_CONTAINER_NAME
from tests.main._repo_clone_admission_helpers import (
    host_fixture,
    invoke,
    refusal,
    stats,
)
from tests.main.repo_handler_helpers import init_git_repo, repo_record, set_git_origin


@pytest.mark.parametrize("low", ["target", "primary", "stage"])
def test_research_checks_workspace_seed_and_stage_before_bootstrap(
    low: str, host: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    seed = host / "sase/repos/research"
    target = tmp_path / "demo_12/sase/repos/research"
    stage = target.parent / CLONE_STAGE_CONTAINER_NAME
    stage.mkdir(parents=True)
    seed.parent.mkdir(parents=True)
    record = replace(
        repo_record(
            tmp_path,
            name="research",
            kind="sidecar",
            remote_url=str(tmp_path / "remote"),
        ),
        path=str(seed),
        exists=False,
    )
    low_volume = {"primary": seed.parent, "target": target.parent, "stage": stage}[low]

    def probe(path: Path) -> SimpleNamespace:
        return stats(99 if path == low_volume else 101)

    with (
        patch(
            "sase.main.repo_handler.collect_repo_inventory",
            return_value=RepoInventory((record,)),
        ),
        patch("sase.linked_repos.sdd_sidecar_clone_dirname", return_value="research"),
        patch.object(clone_admission, "statvfs", side_effect=probe),
        patch(
            "sase.sdd._store_link.ensure_sidecar_sdd_clone", side_effect=AssertionError
        ),
        patch(
            "sase.main.workspace_handler_list.ensure_workspace_checkout",
            side_effect=AssertionError,
        ),
    ):
        assert invoke("research") != 0
    refusal(capsys, tmp_path, str(low_volume))
    assert not seed.exists() and not target.exists()
    assert not list(stage.iterdir())


@pytest.mark.parametrize("ensure", [False, True])
def test_remote_cutover_refusal_preserves_existing_checkout(
    ensure: bool, host: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "demo_12/sase/repos/research"
    init_git_repo(target)
    set_git_origin(target, str(tmp_path / "old.git"))
    record = repo_record(
        tmp_path,
        name="research",
        kind="sidecar",
        remote_url=str(tmp_path / "new.git"),
        clones=(RepoCloneRecord(12, str(target), True),),
    )
    with (
        patch(
            "sase.main.repo_handler.collect_repo_inventory",
            return_value=RepoInventory((record,)),
        ),
        patch("sase.linked_repos.sdd_sidecar_clone_dirname", return_value="research"),
        patch(
            "sase._linked_repo_workspaces.move_aside_for_background_delete",
            side_effect=AssertionError,
        ),
    ):
        assert invoke("research", ensure=ensure) != 0
    refusal(capsys, tmp_path, str(target))
    assert (target / "README.md").read_text() == "fixture\n"
    assert not (target.parent / CLONE_STAGE_CONTAINER_NAME).exists()


def test_dirty_matching_research_reuse_needs_no_seed_or_probe(
    host: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "demo_12/sase/repos/research"
    remote = str(tmp_path / "matching.git")
    init_git_repo(target)
    set_git_origin(target, remote)
    (target / "README.md").write_text("local work")
    record = repo_record(tmp_path, name="research", kind="sidecar", remote_url=remote)
    with (
        patch(
            "sase.main.repo_handler.collect_repo_inventory",
            return_value=RepoInventory((record,)),
        ),
        patch("sase.linked_repos.sdd_sidecar_clone_dirname", return_value="research"),
        patch.object(clone_admission, "statvfs", side_effect=AssertionError),
        patch(
            "sase.sdd._store_link.ensure_sidecar_sdd_clone", side_effect=AssertionError
        ),
    ):
        assert invoke("research") == 0
    assert capsys.readouterr().out == f"{target.resolve()}\n"
    assert (target / "README.md").read_text() == "local work"


def test_reference_fallback_rechecks_space_and_preserves_old_checkout(
    host: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from sase.sdd import _commit

    target = tmp_path / "demo_12/sase/repos/research"
    remote = tmp_path / "origin"
    init_git_repo(remote)
    init_git_repo(target)
    set_git_origin(target, str(tmp_path / "old.git"))
    record = repo_record(
        tmp_path,
        name="research",
        kind="sidecar",
        remote_url=str(remote),
        clones=(RepoCloneRecord(12, str(target), True),),
    )
    subprocess.run(["git", "clone", "-q", str(remote), record.path], check=True)
    available = Mock(return_value=stats(101))
    run_git = _commit.run_sdd_git
    attempts = []

    def fail_reference(args: list[str], **kwargs):
        if args[0] != "clone":
            return run_git(args, **kwargs)
        attempts.append(args)
        available.return_value = stats(99)
        return subprocess.CompletedProcess(args, 128, "", "reference unavailable")

    with (
        patch(
            "sase.main.repo_handler.collect_repo_inventory",
            return_value=RepoInventory((record,)),
        ),
        patch.object(clone_admission, "statvfs", available),
        patch.object(_commit, "run_sdd_git", side_effect=fail_reference),
        # Pin the reference-clone path; the Git mirror would serve otherwise.
        patch(
            "sase.workspace_provider.git_mirror.git_mirror_cache_enabled",
            return_value=False,
        ),
        patch(
            "sase._linked_repo_workspaces.move_aside_for_background_delete",
            side_effect=AssertionError,
        ),
    ):
        assert invoke("research", ensure=True) != 0
    assert len(attempts) == 1 and "--reference-if-able" in attempts[0]
    refusal(capsys, tmp_path, "available 99 bytes")
    assert (target / "README.md").read_text() == "fixture\n"
    assert not any(
        p.is_dir() for p in (target.parent / CLONE_STAGE_CONTAINER_NAME).iterdir()
    )


def test_legacy_ensure_refuses_before_sidecar_io(
    host: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from sase.sdd._store_types import SddStore

    target = host / "sase/repos/research"
    primary = replace(
        repo_record(tmp_path, name="demo", kind="primary"), path=str(host)
    )
    store = SddStore(
        storage="sidecar_repos",
        sdd_dir=host / "sase/repos/plans",
        repo_root=host,
        sidecar_dirs={"research": target},
        sidecar_remote_urls={"research": str(tmp_path / "origin.git")},
    )
    with (
        patch(
            "sase.main.repo_handler.collect_repo_inventory",
            return_value=RepoInventory((primary,)),
        ),
        patch("sase.main.repo_handler_path._sdd_role_available", return_value=True),
        patch("sase.sdd.store.resolve_sdd_store", return_value=store),
        patch(
            "sase.sdd._store_link.ensure_sidecar_sdd_clone", side_effect=AssertionError
        ),
    ):
        assert invoke("research", 0, ensure=True) != 0
    refusal(capsys, tmp_path, str(target))
    assert not target.parent.exists()


@pytest.mark.parametrize("ensure", [False, True])
def test_research_refuses_redirected_inventory_path(
    host: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], ensure: bool
) -> None:
    remote = str(tmp_path / "origin.git")
    outside = tmp_path / "outside"
    init_git_repo(outside)
    set_git_origin(outside, remote)
    slot = host / "sase/repos/research"
    slot.parent.mkdir(parents=True)
    slot.symlink_to(outside)
    record = replace(
        repo_record(tmp_path, name="research", kind="sidecar", remote_url=remote),
        path=str(slot.resolve()),
    )
    with patch(
        "sase.main.repo_handler.collect_repo_inventory",
        return_value=RepoInventory((record,)),
    ):
        assert invoke("research", 0, ensure=ensure) != 0
    output = capsys.readouterr()
    assert not output.out and "redirected" in output.err
    assert not opened_linked_repo_records(tmp_path / "artifacts")
    assert not read_repo_open_events(project="demo")
