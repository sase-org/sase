"""Exercise repo open resolution, preflight and staging with local fixtures."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from sase.core import clone_admission
from sase.linked_repos import opened_external_repo_records, opened_linked_repo_records
from sase.main.parser import create_parser
from sase.main.repo_handler import handle_repo_command
from sase.repo_inventory import RepoCloneRecord, RepoInventory
from sase.repo_open_log import read_repo_open_events
from sase.sdd._store_clone_transaction import CLONE_STAGE_CONTAINER_NAME
from sase.workspace_provider import ExternalRepoCloneResult
from tests.main.repo_handler_helpers import (
    init_git_repo,
    project_context,
    project_record,
    repo_record,
    set_git_origin,
)


def _stats(available: int) -> SimpleNamespace:
    return SimpleNamespace(f_bavail=available, f_frsize=1)


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path / "artifacts"))
    monkeypatch.setenv("SASE_AGENT_NAME", "admission-test")
    monkeypatch.delenv("SASE_WORKSPACE_ROOT", raising=False)
    monkeypatch.setattr(
        "sase.main.workspace_handler.load_merged_config",
        lambda: {"workspace": {"root": "adjacent"}},
    )
    ctx = project_context(tmp_path)
    monkeypatch.setattr(
        "sase.main.workspace_handler._resolve_project_context", lambda _: ctx
    )
    monkeypatch.setattr(
        "sase.main.repo_open_external.list_project_records", lambda *args, **kwargs: []
    )
    monkeypatch.setattr(
        "sase.main.repo_handler.collect_repo_inventory",
        lambda **kwargs: RepoInventory(()),
    )
    # A project-local override must not reduce the machine floor.
    monkeypatch.setattr(
        "sase.main.repo_handler.load_merged_config",
        lambda: {"workspace": {"repo_clone_min_free_bytes": 0}},
    )
    monkeypatch.setattr(
        "sase.config.core.load_merged_config_for_local_path",
        lambda path, **kwargs: {
            "workspace": {"repo_clone_min_free_bytes": 100 if path is None else 0}
        },
    )
    monkeypatch.setattr(clone_admission, "statvfs", lambda path: _stats(99))
    return Path(ctx.primary_workspace_dir)


def _invoke(name: str, workspace: int = 12, *, ensure: bool = False) -> int:
    argv = (
        ["path", name, "--ensure"] if ensure else ["open", name, "-r", "exercise floor"]
    )
    args = create_parser().parse_args(
        ["repo", *argv, "-p", "demo", "-w", str(workspace)]
    )
    with pytest.raises(SystemExit) as result:
        handle_repo_command(args)
    return int(result.value.code)


def _refusal(capsys: pytest.CaptureFixture[str], tmp_path: Path, detail: str) -> None:
    output = capsys.readouterr()
    assert output.out == ""
    assert detail in output.err
    assert "100 bytes" in output.err and "retry" in output.err
    assert not read_repo_open_events(project="demo")
    assert not opened_external_repo_records(tmp_path / "artifacts")
    assert not opened_linked_repo_records(tmp_path / "artifacts")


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
        assert _invoke(name) != 0
    _refusal(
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
        assert _invoke("acme/widget") != 0
    output = capsys.readouterr()
    assert output.out == ""
    assert "workspace.repo_clone_min_free_bytes" in output.err
    assert not (tmp_path / "demo_12").exists()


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
        assert _invoke("gh:acme/widget") != 0
    _refusal(capsys, tmp_path, "sase/repos/linked/core")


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
        return _stats(99 if path == low_volume else 101)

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
        assert _invoke("research") != 0
    _refusal(capsys, tmp_path, str(low_volume))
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
        assert _invoke("research", ensure=ensure) != 0
    _refusal(capsys, tmp_path, str(target))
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
        assert _invoke("research") == 0
    assert capsys.readouterr().out == f"{target.resolve()}\n"
    assert (target / "README.md").read_text() == "local work"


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
        patch.object(clone_admission, "statvfs", return_value=_stats(100)) as probe,
    ):
        assert _invoke(name, 0) == 0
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
        assert _invoke(name, 0) == 0
        assert capsys.readouterr().out == f"{dest}\n"
        assert (dest / "README.md").read_text() == "dirty"
        assert provider.call_count == (0 if registered else 1)


def test_provider_wait_rechecks_before_clone(
    host: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    available = Mock(return_value=_stats(101))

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
        assert _invoke("gh:acme/widget", 0) != 0
    _refusal(capsys, tmp_path, "volume offline")
    assert not list(host.rglob("*clone-tmp*"))
    assert not (host / "sase/repos/external/gh/acme/widget").exists()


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
    available = Mock(return_value=_stats(101))
    run_git = _commit.run_sdd_git
    attempts = []

    def fail_reference(args: list[str], **kwargs):
        if args[0] != "clone":
            return run_git(args, **kwargs)
        attempts.append(args)
        available.return_value = _stats(99)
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
        assert _invoke("research", ensure=True) != 0
    assert len(attempts) == 1 and "--reference-if-able" in attempts[0]
    _refusal(capsys, tmp_path, "available 99 bytes")
    assert (target / "README.md").read_text() == "fixture\n"
    assert not any(
        p.is_dir() for p in (target.parent / CLONE_STAGE_CONTAINER_NAME).iterdir()
    )


def test_linked_local_clone_rechecks_after_host_preparation(
    host: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    linked = repo_record(tmp_path, name="core", kind="linked")
    origin = tmp_path / "origin"
    init_git_repo(origin)
    subprocess.run(["git", "clone", "-q", str(origin), linked.path], check=True)
    available = Mock(return_value=_stats(101))
    workspace = tmp_path / "demo_12"

    def prepare_host(*args, **kwargs):
        available.return_value = _stats(99)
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
        assert _invoke("core") != 0
    prepare.assert_called_once()
    _refusal(capsys, tmp_path, "available 99 bytes")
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
    available = Mock(return_value=_stats(101))
    set_url = checkout.set_origin_url

    def finish_clone(path: str, url: str):
        assert Path(path) != target
        assert (Path(path) / "README.md").read_text() == "fixture\n"
        assert target.exists() == corrupt
        if corrupt:
            available.return_value = _stats(99)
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
        result = _invoke("core")
        finish.assert_called_once()
        if corrupt:
            assert result != 0
            _refusal(capsys, tmp_path, "available 99 bytes")
            assert (target / ".git/index").read_bytes() == b"broken"
        else:
            assert result == 0
            assert capsys.readouterr().out == f"{target.resolve()}\n"
            assert (target / "README.md").read_text() == "fixture\n"
            (target / "README.md").write_text("local edit")
            available.side_effect = AssertionError("unexpected admission on reuse")
            assert _invoke("core") == 0
            assert (target / "README.md").read_text() == "local edit"
    assert not list(target.parent.glob(".linked-clone-*"))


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
            return_value=_stats(99 if boundary == "existing" else 100),
        ),
    ):
        assert _invoke("acme/widget", 0) != 0
    if boundary == "existing" and invalid != "symlink":
        _refusal(capsys, tmp_path, str(target))
    else:
        output = capsys.readouterr()
        assert not output.out and output.err
        assert not read_repo_open_events(project="demo")
        assert not opened_external_repo_records(tmp_path / "artifacts")
    assert not list(target.parent.glob("*.clone-tmp-*"))
    assert target.exists() == (boundary != "stage")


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
        patch.object(clone_admission, "statvfs", return_value=_stats(100)) as probe,
        patch("subprocess.run", side_effect=inspect_fetch),
    ):
        assert _invoke("core") == 0
        assert capsys.readouterr().out == f"{target}\n"
        assert observed[0] == config(target) == ("0", "false")
        assert config(primary) == ("", "")
        ensure_git_clone_at(str(primary), 12, str(numbered))
        assert observed[-1] == config(numbered) == ("", "")
        probe.side_effect = AssertionError("reopen must not probe")
        observed.clear()
        assert _invoke("core") == 0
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
        assert _invoke("core") != 0
    _refusal(capsys, tmp_path, str(target))
    assert (target / "README.md").read_text() == "fixture\n"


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
        assert _invoke("research", 0, ensure=True) != 0
    _refusal(capsys, tmp_path, str(target))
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
        assert _invoke("research", 0, ensure=ensure) != 0
    output = capsys.readouterr()
    assert not output.out and "redirected" in output.err
    assert not opened_linked_repo_records(tmp_path / "artifacts")
    assert not read_repo_open_events(project="demo")
