"""External repo and floor config clone admission tests."""

from __future__ import annotations

from pathlib import Path
import subprocess
from unittest.mock import Mock, patch

import pytest

from sase.core import clone_admission
from sase.linked_repos import opened_external_repo_records
from sase.repo_open_log import read_repo_open_events
from sase.workspace_provider import ExternalRepoCloneResult
from tests.main._repo_clone_admission_helpers import (
    host_fixture,
    invoke,
    refusal,
    stats,
)
from tests.main.repo_handler_helpers import (
    init_git_repo,
    project_record,
    set_git_origin,
)


@pytest.mark.parametrize("name", ["gh:acme/widget", "other"])
def test_external_refusal_precedes_host_and_provider_io(
    name: str, host: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "project"
    init_git_repo(source)
    with (
        patch(
            "sase.main.repo_open_external.list_project_records",
            return_value=[project_record("other", source)],
        ),
        patch(
            "sase.main.workspace_handler_list.ensure_workspace_checkout",
            side_effect=AssertionError,
        ),
        patch(
            "sase.main.repo_open_external.get_external_repo_schemes",
            side_effect=AssertionError,
        ),
        patch(
            "sase.workspace_provider.utils.ensure_git_clone_at",
            side_effect=AssertionError,
        ),
    ):
        assert invoke(name) != 0
    refusal(
        capsys,
        tmp_path,
        "external/gh/acme/widget"
        if name.startswith("gh:")
        else "external/projects/other",
    )
    assert not (tmp_path / "demo_12").exists()


def test_malformed_floor_is_a_cli_error(
    host: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with patch(
        "sase.config.core.load_merged_config_for_local_path",
        return_value={"workspace": {"repo_clone_min_free_bytes": True}},
    ):
        assert invoke("acme/widget") != 0
    output = capsys.readouterr()
    assert output.out == ""
    assert "workspace.repo_clone_min_free_bytes" in output.err
    assert not (tmp_path / "demo_12").exists()


@pytest.mark.parametrize("registered", [False, True])
def test_admitted_external_clone_and_dirty_reuse_below_floor(
    registered: bool, host: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    origin = tmp_path / "origin"
    source = tmp_path / "source"
    init_git_repo(origin)
    subprocess.run(["git", "clone", "-q", str(origin), str(source)], check=True)
    projects = [project_record("other", source)] if registered else []
    name = "other" if registered else "acme/widget"

    def clone(_scheme: str, ref: str, dest: str) -> ExternalRepoCloneResult:
        subprocess.run(["git", "clone", "-q", str(origin), dest], check=True)
        subprocess.run(
            ["git", "remote", "set-url", "origin", f"git@github.com:{ref}.git"],
            cwd=dest,
            check=True,
        )
        return ExternalRepoCloneResult(
            canonical_name=f"gh:{ref}", dest_dir=dest, default_branch="main"
        )

    with (
        patch(
            "sase.main.repo_open_external.list_project_records", return_value=projects
        ),
        patch(
            "sase.main.repo_open_external.get_external_repo_schemes",
            return_value={"gh"},
        ),
        patch(
            "sase.main.repo_open_external.clone_external_repo", side_effect=clone
        ) as provider,
        patch.object(clone_admission, "statvfs", return_value=stats(100)) as probe,
    ):
        assert invoke(name, 0) == 0
        dest = Path(capsys.readouterr().out.strip())
        assert (dest / ".git").is_dir()
        if registered:
            for key, expected in (("gc.auto", "0"), ("maintenance.auto", "false")):
                assert (
                    subprocess.check_output(
                        ["git", "config", "--local", "--get", key], cwd=dest, text=True
                    ).strip()
                    == expected
                )
        (dest / "README.md").write_text("dirty")
        probe.side_effect = AssertionError("reopen probed free space")
        assert invoke(name, 0) == 0
        assert capsys.readouterr().out == f"{dest}\n"
        assert (dest / "README.md").read_text() == "dirty"
        assert provider.call_count == (0 if registered else 1)


def test_provider_wait_rechecks_before_clone(
    host: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    available = Mock(return_value=stats(101))

    def providers() -> set[str]:
        available.side_effect = PermissionError("volume offline")
        return {"gh"}

    with (
        patch.object(clone_admission, "statvfs", available),
        patch(
            "sase.main.repo_open_external.get_external_repo_schemes",
            side_effect=providers,
        ),
        patch(
            "sase.main.repo_open_external.clone_external_repo",
            side_effect=AssertionError,
        ),
    ):
        assert invoke("gh:acme/widget", 0) != 0
    refusal(capsys, tmp_path, "volume offline")
    assert not list(host.rglob("*clone-tmp*"))
    assert not (host / "sase/repos/external/gh/acme/widget").exists()


@pytest.mark.parametrize("boundary", ["existing", "stage", "winner"])
@pytest.mark.parametrize("invalid", ["empty", "wrong-origin", "symlink"])
def test_external_requires_contained_matching_root(
    host: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    boundary: str,
    invalid: str,
) -> None:
    # Even a matching origin in the parent cannot turn a child into a clone.
    expected = "git@github.com:acme/widget.git"
    set_git_origin(host, expected)
    target = host / "sase/repos/external/gh/acme/widget"

    def make_invalid(path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        if invalid == "empty":
            path.mkdir()
        elif invalid == "symlink":
            other = tmp_path / "other"
            init_git_repo(other)
            set_git_origin(other, expected)
            path.symlink_to(other, target_is_directory=True)
        else:
            init_git_repo(path)
            set_git_origin(path, "git@github.com:other/widget.git")

    def clone(_scheme: str, _ref: str, dest: str) -> ExternalRepoCloneResult:
        assert boundary != "existing"
        if boundary == "stage":
            make_invalid(Path(dest))
        else:
            init_git_repo(Path(dest))
            set_git_origin(Path(dest), expected)
            make_invalid(target)
        return ExternalRepoCloneResult(
            canonical_name="gh:acme/widget", dest_dir=dest, default_branch="main"
        )

    if boundary == "existing":
        make_invalid(target)
    with (
        patch(
            "sase.main.repo_open_external.get_external_repo_schemes",
            return_value={"gh"},
        ),
        patch("sase.main.repo_open_external.clone_external_repo", side_effect=clone),
        patch.object(
            clone_admission,
            "statvfs",
            return_value=stats(99 if boundary == "existing" else 100),
        ),
    ):
        assert invoke("acme/widget", 0) != 0
    if boundary == "existing" and invalid != "symlink":
        refusal(capsys, tmp_path, str(target))
    else:
        output = capsys.readouterr()
        assert not output.out and output.err
        assert not read_repo_open_events(project="demo")
        assert not opened_external_repo_records(tmp_path / "artifacts")
    assert not list(target.parent.glob("*.clone-tmp-*"))
    assert target.exists() == (boundary != "stage")
