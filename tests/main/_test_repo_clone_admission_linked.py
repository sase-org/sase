"""Configured linked repo clone admission tests."""

from __future__ import annotations

from pathlib import Path
import subprocess
from unittest.mock import Mock, patch

import pytest

from sase.core import clone_admission
from sase.repo_inventory import RepoInventory
from tests.main._repo_clone_admission_helpers import (
    host_fixture,
    invoke,
    refusal,
    stats,
)
from tests.main.repo_handler_helpers import init_git_repo, repo_record, set_git_origin


def test_github_redirect_checks_configured_linked_target(
    host: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    linked = repo_record(tmp_path, name="core", kind="linked")
    set_git_origin(Path(linked.path), "git@github.com:acme/widget.git")
    with (
        patch(
            "sase.main.repo_handler.collect_repo_inventory",
            return_value=RepoInventory((linked,)),
        ),
        patch(
            "sase.sdd.files.ensure_bare_git_sdd_initialized", side_effect=AssertionError
        ),
        patch(
            "sase.main.repo_open_external.clone_external_repo",
            side_effect=AssertionError,
        ),
    ):
        assert invoke("gh:acme/widget") != 0
    refusal(capsys, tmp_path, "sase/repos/linked/core")


def test_linked_local_clone_rechecks_after_host_preparation(
    host: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    linked = repo_record(tmp_path, name="core", kind="linked")
    origin = tmp_path / "origin"
    init_git_repo(origin)
    subprocess.run(["git", "clone", "-q", str(origin), linked.path], check=True)
    available = Mock(return_value=stats(101))
    workspace = tmp_path / "demo_12"

    def prepare_host(*args, **kwargs):
        available.return_value = stats(99)
        return str(workspace)

    with (
        patch(
            "sase.main.repo_handler.collect_repo_inventory",
            return_value=RepoInventory((linked,)),
        ),
        patch(
            "sase.main.workspace_handler_list.ensure_workspace_checkout",
            side_effect=prepare_host,
        ) as prepare,
        patch("sase.sdd.files.ensure_bare_git_sdd_initialized"),
        patch.object(clone_admission, "statvfs", available),
    ):
        assert invoke("core") != 0
    prepare.assert_called_once()
    refusal(capsys, tmp_path, "available 99 bytes")
    assert not workspace.exists()


@pytest.mark.parametrize("corrupt", [False, True])
def test_linked_clone_is_private_until_ready(
    host: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], corrupt: bool
) -> None:
    from sase.workspace_provider import _utils_checkout_clone as checkout

    linked = repo_record(tmp_path, name="core", kind="linked")
    origin = tmp_path / "origin"
    init_git_repo(origin)
    subprocess.run(["git", "clone", "-q", str(origin), linked.path], check=True)
    workspace = tmp_path / "demo_12"
    target = workspace / "sase/repos/linked/core"
    if corrupt:
        init_git_repo(target)
        (target / ".git/index").write_bytes(b"broken")
    available = Mock(return_value=stats(101))
    set_url = checkout.set_origin_url

    def finish_clone(path: str, url: str):
        assert Path(path) != target
        assert (Path(path) / "README.md").read_text() == "fixture\n"
        assert target.exists() == corrupt
        if corrupt:
            available.return_value = stats(99)
        return set_url(path, url)

    with (
        patch(
            "sase.main.repo_handler.collect_repo_inventory",
            return_value=RepoInventory((linked,)),
        ),
        patch(
            "sase.main.workspace_handler_list.ensure_workspace_checkout",
            return_value=str(workspace),
        ),
        patch("sase.sdd.files.ensure_bare_git_sdd_initialized"),
        patch.object(clone_admission, "statvfs", available),
        patch.object(checkout, "set_origin_url", side_effect=finish_clone) as finish,
    ):
        result = invoke("core")
        finish.assert_called_once()
        if corrupt:
            assert result != 0
            refusal(capsys, tmp_path, "available 99 bytes")
            assert (target / ".git/index").read_bytes() == b"broken"
        else:
            assert result == 0
            assert capsys.readouterr().out == f"{target.resolve()}\n"
            assert (target / "README.md").read_text() == "fixture\n"
            (target / "README.md").write_text("local edit")
            available.side_effect = AssertionError("unexpected admission on reuse")
            assert invoke("core") == 0
            assert (target / "README.md").read_text() == "local edit"
    assert not list(target.parent.glob(".linked-clone-*"))


@pytest.mark.parametrize("floor", [0, 100])
def test_linked_gc_is_disabled_before_fetch_only_for_on_demand_clones(
    host: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], floor: int
) -> None:
    from sase.workspace_provider.utils import ensure_git_clone_at

    linked = repo_record(tmp_path, name="core", kind="linked")
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-q", str(origin)], check=True)
    primary = Path(linked.path)
    set_git_origin(primary, str(origin))
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=fixture",
            "-c",
            "user.email=fixture@example.org",
            "commit",
            "--allow-empty",
            "-qm",
            "fixture",
        ],
        cwd=primary,
        check=True,
    )
    workspace = tmp_path / "demo_12"
    target = workspace / "sase/repos/linked/core"
    numbered = tmp_path / "numbered"
    run = subprocess.run
    observed = []

    def config(path: Path) -> tuple[str, ...]:
        return tuple(
            run(
                ["git", "config", "--local", "--get", key],
                cwd=path,
                capture_output=True,
                text=True,
            ).stdout.strip()
            for key in ("gc.auto", "maintenance.auto")
        )

    def inspect_fetch(argv, **kwargs):
        if argv[:2] == ["git", "fetch"]:
            observed.append(config(Path(kwargs["cwd"])))
        return run(argv, **kwargs)

    with (
        patch(
            "sase.main.repo_handler.collect_repo_inventory",
            return_value=RepoInventory((linked,)),
        ),
        patch(
            "sase.main.workspace_handler_list.ensure_workspace_checkout",
            return_value=str(workspace),
        ),
        patch("sase.sdd.files.ensure_bare_git_sdd_initialized"),
        patch(
            "sase.config.core.load_merged_config_for_local_path",
            return_value={"workspace": {"repo_clone_min_free_bytes": floor}},
        ),
        patch.object(clone_admission, "statvfs", return_value=stats(100)) as probe,
        patch("subprocess.run", side_effect=inspect_fetch),
    ):
        assert invoke("core") == 0
        assert capsys.readouterr().out == f"{target}\n"
        assert observed[0] == config(target) == ("0", "false")
        assert config(primary) == ("", "")
        ensure_git_clone_at(str(primary), 12, str(numbered))
        assert observed[-1] == config(numbered) == ("", "")
        probe.side_effect = AssertionError("reopen must not probe")
        observed.clear()
        assert invoke("core") == 0
        assert not observed


def test_wrong_linked_origin_does_not_bypass_floor(
    host: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    linked = repo_record(tmp_path, name="core", kind="linked")
    set_git_origin(Path(linked.path), str(tmp_path / "expected.git"))
    target = tmp_path / "demo_12/sase/repos/linked/core"
    init_git_repo(target)
    set_git_origin(target, str(tmp_path / "other.git"))
    with patch(
        "sase.main.repo_handler.collect_repo_inventory",
        return_value=RepoInventory((linked,)),
    ):
        assert invoke("core") != 0
    refusal(capsys, tmp_path, str(target))
    assert (target / "README.md").read_text() == "fixture\n"
