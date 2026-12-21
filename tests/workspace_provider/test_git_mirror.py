"""Real-Git and wiring tests for the per-host bare mirror cache."""

from __future__ import annotations

import multiprocessing
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from typing import Any

import pytest

from sase.core.clone_admission import CloneAdmission, CloneAdmissionError
from sase.external_repos import parse_external_repo_ref
from sase.main.repo_open_external import _clone_provider_external
from sase.workspace_provider import ExternalRepoCloneResult
from sase.workspace_provider._git_mirror_git import (
    REPACK_PACK_COUNT_THRESHOLD,
    _maybe_repack,
    _pack_files,
)
from sase.workspace_provider._git_mirror_store import (
    LAST_USED_STAMP,
    MirrorRootError,
    default_mirror_cache_root,
    ensure_mirror_root,
    fallback_mirror_cache_root,
    hardlink_copy_detected,
    mirror_path_for_key,
    record_hardlink_copy,
    select_mirror_cache_root,
)
from sase.workspace_provider._registry import external_git_source
from sase.workspace_provider.git_mirror import (
    ExternalGitSource,
    MirrorUnavailable,
    _parse_external_git_source,
    clone_from_mirror,
    git_mirror_cache_enabled,
    _mirror_store_key,
    try_clone_provider_mirror,
)
from sase.workspace_provider.utils import non_interactive_git_env
from tests.main.repo_handler_helpers import init_git_repo


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        env=non_interactive_git_env(),
        stdin=subprocess.DEVNULL,
    )
    return result.stdout.strip()


def _make_remote(tmp_path: Path) -> tuple[Path, Path]:
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    _git(tmp_path, "init", "--bare", "-b", "main", str(remote))
    _git(tmp_path, "clone", str(remote), str(work))
    (work / "README.md").write_text("one\n", encoding="utf-8")
    _git(work, "add", "README.md")
    _git(work, "commit", "-m", "initial")
    _git(work, "branch", "-M", "main")
    _git(work, "push", "-u", "origin", "main")
    _git(remote, "symbolic-ref", "HEAD", "refs/heads/main")
    _git(remote, "repack", "-ad")
    return remote, work


def _source(
    remote: Path, *, owner: str = "acme", name: str = "widget"
) -> ExternalGitSource:
    return ExternalGitSource(
        canonical_name=f"gh:{owner}/{name}",
        host="github.com",
        owner=owner,
        name=name,
        transport_urls=(str(remote),),
        timeout=30.0,
    )


def _admission(tmp_path: Path, dest: Path, *, floor: int = 0) -> CloneAdmission:
    return CloneAdmission(
        host_primary_dir=str(tmp_path / "primary"),
        workspace_num=12,
        repo_role="github",
        target=dest,
        floor_bytes=floor,
        reuse=False,
    )


def _mirror(source: ExternalGitSource, cache_home: Path) -> Path:
    root = cache_home / "sase" / "git-mirrors" / "v1"
    return mirror_path_for_key(root, _mirror_store_key(source, "gh"))


def _alternates(clone: Path) -> Path:
    return clone / ".git" / "objects" / "info" / "alternates"


def _pack_inodes(repo: Path) -> set[int]:
    return {path.stat().st_ino for path in _pack_files(repo)}


def _enable_cache(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sase.workspace_provider.git_mirror.git_mirror_cache_enabled",
        lambda _host: True,
    )


@pytest.fixture
def cache_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "xdg-cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(home))
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    monkeypatch.setenv("SASE_TMPDIR", str(tmp_path / "sase-tmp"))
    return home


def _concurrent_clone(
    dest: str,
    remote: str,
    cache: str,
    state: str,
    tmpdir: str,
    primary: str,
) -> None:
    os.environ["XDG_CACHE_HOME"] = cache
    os.environ["SASE_HOME"] = state
    os.environ["SASE_TMPDIR"] = tmpdir
    target = Path(dest)
    source = _source(Path(remote))
    admission = CloneAdmission(primary, 12, "github", target, 0, False)
    result = clone_from_mirror(source, target, admission=admission, scheme="gh")
    assert target.is_dir()
    assert result.canonical_name == "gh:acme/widget"
    assert not _alternates(target).exists()


def test_default_root_uses_xdg_cache_home(tmp_path: Path) -> None:
    env = {"XDG_CACHE_HOME": str(tmp_path / "cache")}
    assert default_mirror_cache_root(env=env) == tmp_path / "cache/sase/git-mirrors/v1"


def test_fallback_root_is_under_managed_workspace_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_WORKSPACE_ROOT", str(tmp_path / "workspaces"))
    assert fallback_mirror_cache_root(env=os.environ) == (
        tmp_path / "workspaces/.git-mirrors/v1"
    )


def test_select_root_prefers_xdg_when_same_device(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "clone"
    dest.mkdir()
    monkeypatch.setattr(
        "sase.workspace_provider._git_mirror_store._stat_device",
        lambda _path: 1,
    )
    env = {"XDG_CACHE_HOME": str(tmp_path / "cache")}
    assert select_mirror_cache_root(dest, env=env) == (
        tmp_path / "cache/sase/git-mirrors/v1"
    )


def test_select_root_rejects_when_both_roots_differ(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "clone"
    dest.mkdir()
    monkeypatch.setattr(
        "sase.workspace_provider._git_mirror_store._stat_device",
        lambda path: 1 if path == dest else 2,
    )
    with pytest.raises(MirrorRootError, match="different device"):
        select_mirror_cache_root(dest)


def test_ensure_mirror_root_is_mode_0700_and_refuses_symlink(tmp_path: Path) -> None:
    root = tmp_path / "mirrors" / "v1"
    ensure_mirror_root(root)
    assert root.is_dir()
    assert root.stat().st_mode & 0o777 == 0o700

    target = tmp_path / "real"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target)
    with pytest.raises(MirrorRootError, match="real directory"):
        ensure_mirror_root(link)


def test_store_key_appends_git_and_ignores_local_urls(cache_home: Path) -> None:
    source = _source(cache_home / "local.git")
    assert _mirror_store_key(source, "gh") == "v1/github/github.com/acme/widget.git"


@pytest.mark.parametrize(
    "mapping, match",
    [
        (None, "did not provide"),
        (
            {
                "canonical_name": "gh:other/widget",
                "host": "github.com",
                "owner": "acme",
                "name": "widget",
                "transport_urls": ["git@github.com:acme/widget.git"],
                "timeout": 1,
            },
            "canonical name",
        ),
        (
            {
                "canonical_name": "gh:acme/widget",
                "host": "github.com",
                "owner": "acme",
                "name": "widget",
                "transport_urls": [],
                "timeout": 1,
            },
            "transport_urls",
        ),
        (
            {
                "canonical_name": "gh:acme/widget",
                "host": "github.com",
                "owner": "acme",
                "name": "widget",
                "transport_urls": ["git@github.com:acme/widget.git"],
                "timeout": 0,
            },
            "timeout",
        ),
    ],
)
def test_parse_external_git_source_rejects_invalid_mappings(
    mapping: dict[str, object] | None, match: str
) -> None:
    ref = parse_external_repo_ref("gh:acme/widget")
    with pytest.raises(MirrorUnavailable, match=match):
        _parse_external_git_source(mapping, ref)


def test_parse_external_git_source_accepts_casefold_owner() -> None:
    ref = parse_external_repo_ref("gh:Acme/Widget")
    source = _parse_external_git_source(
        {
            "canonical_name": "gh:Acme/Widget",
            "host": "github.com",
            "owner": "acme",
            "name": "widget",
            "transport_urls": ["git@github.com:acme/widget.git"],
            "timeout": 5,
        },
        ref,
    )
    assert source.owner == "acme"
    assert source.name == "widget"


def test_cache_off_and_share_git_objects_veto(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sase.config.core.load_merged_config_for_local_path",
        lambda path: {"workspace": {"git_mirror_cache": False}},
    )
    assert git_mirror_cache_enabled("/tmp/p") is False
    monkeypatch.setattr(
        "sase.config.core.load_merged_config_for_local_path",
        lambda path: {
            "workspace": {"git_mirror_cache": True, "share_git_objects": False}
        },
    )
    assert git_mirror_cache_enabled("/tmp/p") is False
    monkeypatch.setattr(
        "sase.config.core.load_merged_config_for_local_path",
        lambda path: {
            "workspace": {"git_mirror_cache": True, "share_git_objects": True}
        },
    )
    assert git_mirror_cache_enabled("/tmp/p") is True


def test_try_clone_skips_when_cache_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "clone"
    monkeypatch.setattr(
        "sase.workspace_provider.git_mirror.git_mirror_cache_enabled",
        lambda _host: False,
    )
    monkeypatch.setattr(
        "sase.workspace_provider.git_mirror._clone_provider_from_mirror",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("off")),
    )
    assert (
        try_clone_provider_mirror(
            parse_external_repo_ref("gh:acme/widget"),
            dest,
            _admission(tmp_path, dest),
        )
        is None
    )
    assert not dest.exists()


def test_try_clone_provider_mirror_serves_when_enabled(
    tmp_path: Path, cache_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, _work = _make_remote(tmp_path)
    dest = tmp_path / "clone"
    _enable_cache(monkeypatch)
    monkeypatch.setattr(
        "sase.workspace_provider._registry.external_git_source",
        lambda _scheme, _ref: {
            "canonical_name": "gh:acme/widget",
            "host": "github.com",
            "owner": "acme",
            "name": "widget",
            "transport_urls": [str(remote)],
            "timeout": 30,
        },
    )
    result = try_clone_provider_mirror(
        parse_external_repo_ref("gh:acme/widget"),
        dest,
        _admission(tmp_path, dest),
    )
    assert result is not None
    assert Path(result.dest_dir) == dest
    assert dest.is_dir()
    assert not _alternates(dest).exists()


def test_two_clones_share_pack_inodes_without_alternates(
    tmp_path: Path, cache_home: Path
) -> None:
    remote, _work = _make_remote(tmp_path)
    source = _source(remote)
    first = tmp_path / "clone-a"
    second = tmp_path / "clone-b"
    clone_from_mirror(source, first, admission=_admission(tmp_path, first), scheme="gh")
    clone_from_mirror(
        source, second, admission=_admission(tmp_path, second), scheme="gh"
    )
    shared = _pack_inodes(first) & _pack_inodes(second)
    assert shared
    assert not _alternates(first).exists()
    assert not _alternates(second).exists()
    mirror = _mirror(source, cache_home)
    assert (mirror / LAST_USED_STAMP).is_file()
    assert shared & _pack_inodes(mirror)


def test_live_clones_survive_mirror_deletion(tmp_path: Path, cache_home: Path) -> None:
    remote, _work = _make_remote(tmp_path)
    source = _source(remote)
    clone = tmp_path / "clone"
    clone_from_mirror(source, clone, admission=_admission(tmp_path, clone), scheme="gh")
    shutil.rmtree(_mirror(source, cache_home))
    _git(clone, "fsck", "--full")
    blob = _git(clone, "rev-parse", "HEAD:README.md")
    assert _git(clone, "cat-file", "-p", blob) == "one"


@pytest.mark.parametrize("admitted", [True, False], ids=["admitted", "automatic"])
def test_successful_serve_reaps_with_host_limits(
    tmp_path: Path, cache_home: Path, monkeypatch: pytest.MonkeyPatch, admitted: bool
) -> None:
    remote, _work = _make_remote(tmp_path)
    clone = tmp_path / "clone"
    hosts: list[str] = []
    reaps: list[dict[str, Any]] = []

    def fake_store(host_primary_dir: str) -> SimpleNamespace:
        hosts.append(host_primary_dir)
        return SimpleNamespace(
            git_mirror_cache_max_bytes=123, git_mirror_cache_idle_ttl_days=2
        )

    prefix = "sase.workspace_provider.git_mirror"
    monkeypatch.setattr(f"{prefix}._host_workspace_store", fake_store)
    monkeypatch.setattr(
        f"{prefix}.reap_mirror_cache_roots", lambda _roots, **kw: reaps.append(kw)
    )
    admission = _admission(tmp_path, clone) if admitted else None
    clone_from_mirror(_source(remote), clone, admission=admission, scheme="gh")
    assert hosts == [str(tmp_path / "primary") if admitted else str(clone)]
    assert reaps == [{"apply": True, "cap_bytes": 123, "idle_ttl_seconds": 172_800}]


def test_force_push_and_tag_deletion_and_default_branch_switch(
    tmp_path: Path, cache_home: Path
) -> None:
    remote, work = _make_remote(tmp_path)
    source = _source(remote)
    first = tmp_path / "clone-1"
    clone_from_mirror(source, first, admission=_admission(tmp_path, first), scheme="gh")
    _git(work, "tag", "v1")
    _git(work, "push", "origin", "v1")
    tagged = tmp_path / "clone-tagged"
    clone_from_mirror(
        source, tagged, admission=_admission(tmp_path, tagged), scheme="gh"
    )
    assert "v1" in _git(tagged, "tag").split()

    (work / "README.md").write_text("rewritten\n", encoding="utf-8")
    _git(work, "add", "README.md")
    _git(work, "commit", "--amend", "-m", "rewritten")
    _git(work, "push", "--force", "origin", "main")
    _git(work, "checkout", "-b", "other")
    (work / "other.txt").write_text("other\n", encoding="utf-8")
    _git(work, "add", "other.txt")
    _git(work, "commit", "-m", "other")
    _git(work, "push", "-u", "origin", "other")
    _git(remote, "symbolic-ref", "HEAD", "refs/heads/other")
    _git(remote, "tag", "-d", "v1")

    second = tmp_path / "clone-2"
    clone_from_mirror(
        source, second, admission=_admission(tmp_path, second), scheme="gh"
    )
    assert (second / "README.md").read_text(encoding="utf-8") == "rewritten\n"
    assert (second / "other.txt").read_text(encoding="utf-8") == "other\n"
    assert "v1" not in _git(second, "tag").split()
    origin_head = _git(second, "symbolic-ref", "refs/remotes/origin/HEAD")
    assert origin_head.endswith("origin/other")


def test_failed_fetch_does_not_serve_stale_clone(
    tmp_path: Path, cache_home: Path
) -> None:
    remote, _work = _make_remote(tmp_path)
    source = _source(remote)
    first = tmp_path / "clone-1"
    clone_from_mirror(source, first, admission=_admission(tmp_path, first), scheme="gh")
    stale = _source(tmp_path / "missing.git")
    second = tmp_path / "clone-2"
    with pytest.raises(MirrorUnavailable, match="fetch failed"):
        clone_from_mirror(
            stale, second, admission=_admission(tmp_path, second), scheme="gh"
        )
    assert not second.exists()
    _git(first, "fsck", "--full")
    assert _mirror(source, cache_home).is_dir()


def test_copy_detected_skips_later_opens(tmp_path: Path, cache_home: Path) -> None:
    remote, _work = _make_remote(tmp_path)
    source = _source(remote)
    dest = tmp_path / "clone"
    root = ensure_mirror_root(default_mirror_cache_root())
    record_hardlink_copy(root)
    assert hardlink_copy_detected(root)
    with pytest.raises(MirrorUnavailable, match="hardlinking"):
        clone_from_mirror(
            source, dest, admission=_admission(tmp_path, dest), scheme="gh"
        )
    assert not dest.exists()
    assert not _mirror(source, cache_home).exists()


def test_cross_device_root_falls_back(
    tmp_path: Path, cache_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, _work = _make_remote(tmp_path)
    source = _source(remote)
    dest = tmp_path / "clone"
    monkeypatch.setattr(
        "sase.workspace_provider.git_mirror.select_mirror_cache_root",
        lambda _dest: (_ for _ in ()).throw(MirrorRootError("different device")),
    )
    with pytest.raises(MirrorUnavailable, match="different device"):
        clone_from_mirror(
            source, dest, admission=_admission(tmp_path, dest), scheme="gh"
        )
    assert not dest.exists()
    assert not (cache_home / "sase" / "git-mirrors" / "v1").exists()


def test_floor_refusal_writes_nothing(
    tmp_path: Path, cache_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, _work = _make_remote(tmp_path)
    source = _source(remote)
    dest = tmp_path / "clone"
    monkeypatch.setattr(
        "sase.core.clone_admission.statvfs",
        lambda _path: SimpleNamespace(f_bavail=1, f_frsize=1),
    )
    with pytest.raises(CloneAdmissionError, match="100 bytes"):
        clone_from_mirror(
            source,
            dest,
            admission=_admission(tmp_path, dest, floor=100),
            scheme="gh",
        )
    assert not dest.exists()
    assert not (cache_home / "sase" / "git-mirrors" / "v1").exists()


def test_try_clone_propagates_floor_and_does_not_fall_back(
    tmp_path: Path, cache_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, _work = _make_remote(tmp_path)
    dest = tmp_path / "clone"
    _enable_cache(monkeypatch)
    monkeypatch.setattr(
        "sase.workspace_provider._registry.external_git_source",
        lambda _scheme, _ref: {
            "canonical_name": "gh:acme/widget",
            "host": "github.com",
            "owner": "acme",
            "name": "widget",
            "transport_urls": [str(remote)],
            "timeout": 30,
        },
    )
    monkeypatch.setattr(
        "sase.core.clone_admission.statvfs",
        lambda _path: SimpleNamespace(f_bavail=1, f_frsize=1),
    )
    with pytest.raises(CloneAdmissionError):
        try_clone_provider_mirror(
            parse_external_repo_ref("gh:acme/widget"),
            dest,
            _admission(tmp_path, dest, floor=100),
        )
    assert not dest.exists()


def test_missing_plugin_source_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "clone"
    _enable_cache(monkeypatch)
    monkeypatch.setattr(
        "sase.workspace_provider._registry.external_git_source",
        lambda _scheme, _ref: None,
    )
    assert (
        try_clone_provider_mirror(
            parse_external_repo_ref("gh:acme/widget"),
            dest,
            _admission(tmp_path, dest),
        )
        is None
    )
    assert not dest.exists()


def test_registry_source_errors_become_none(monkeypatch: pytest.MonkeyPatch) -> None:
    class Broken:
        def external_git_source(self, **_kwargs: object) -> None:
            raise RuntimeError("old plugin")

    monkeypatch.setattr(
        "sase.workspace_provider._registry._get_manager", lambda: Broken()
    )
    assert external_git_source("gh", "acme/widget") is None


def test_maybe_repack_runs_past_pack_count_threshold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[list[str]] = []

    def fake_run(args: Any, **_kwargs: object) -> SimpleNamespace:
        calls.append(list(args))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(
        "sase.workspace_provider._git_mirror_git._pack_files",
        lambda _repo: [tmp_path / f"p{index}.pack" for index in range(3)],
    )
    monkeypatch.setattr("sase.workspace_provider._git_mirror_git.run_git", fake_run)
    _maybe_repack(tmp_path, 1)
    assert calls[0][:2] == ["repack", "--geometric=2"]
    assert "-d" in calls[0]

    calls.clear()
    monkeypatch.setattr(
        "sase.workspace_provider._git_mirror_git._pack_files",
        lambda _repo: [tmp_path / "p0.pack"],
    )
    _maybe_repack(tmp_path, 1)
    assert calls == []
    assert REPACK_PACK_COUNT_THRESHOLD == 3


def test_provider_clone_falls_back_to_plugin_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "stage"
    cloned: list[str] = []

    def clone(_scheme: str, _ref: str, dest_dir: str) -> ExternalRepoCloneResult:
        cloned.append(dest_dir)
        init_git_repo(Path(dest_dir))
        return ExternalRepoCloneResult(
            canonical_name="gh:acme/widget",
            dest_dir=dest_dir,
            default_branch="main",
        )

    monkeypatch.setattr(
        "sase.main.repo_open_external.get_external_repo_schemes", lambda: {"gh"}
    )
    monkeypatch.setattr("sase.main.repo_open_external.clone_external_repo", clone)
    monkeypatch.setattr(
        "sase.workspace_provider.git_mirror.try_clone_provider_mirror",
        lambda *_args, **_kwargs: None,
    )
    _clone_provider_external(
        parse_external_repo_ref("gh:acme/widget"),
        dest,
        _admission(tmp_path, dest),
    )
    assert cloned == [str(dest)]


def test_provider_clone_does_not_fall_back_on_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    dest = tmp_path / "stage"
    monkeypatch.setattr(
        "sase.main.repo_open_external.get_external_repo_schemes", lambda: {"gh"}
    )
    monkeypatch.setattr(
        "sase.main.repo_open_external.clone_external_repo",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("fallback")),
    )
    monkeypatch.setattr(
        "sase.workspace_provider.git_mirror.try_clone_provider_mirror",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            CloneAdmissionError("floor refusal")
        ),
    )
    with pytest.raises(CloneAdmissionError, match="floor refusal"):
        _clone_provider_external(
            parse_external_repo_ref("gh:acme/widget"),
            dest,
            _admission(tmp_path, dest, floor=100),
        )


def test_concurrent_same_key_opens(tmp_path: Path, cache_home: Path) -> None:
    remote, _work = _make_remote(tmp_path)
    context = multiprocessing.get_context("spawn")
    workers = [
        context.Process(
            target=_concurrent_clone,
            args=(
                str(tmp_path / f"clone-{index}"),
                str(remote),
                str(cache_home),
                str(tmp_path / "sase-home"),
                str(tmp_path / "sase-tmp"),
                str(tmp_path / "primary"),
            ),
        )
        for index in range(2)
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
    first = tmp_path / "clone-0"
    second = tmp_path / "clone-1"
    assert _pack_inodes(first) & _pack_inodes(second)
    assert not _alternates(first).exists()
    assert not _alternates(second).exists()
