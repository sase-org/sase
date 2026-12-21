"""Research sidecars served from the per-host Git mirror cache (sase-21s.5)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.core import clone_admission
from sase.core.clone_admission import CloneAdmission, CloneAdmissionError
from sase.linked_repos import materialize_linked_repo_workspace
from sase.sdd._store_clone_mirror import _research_git_source
from sase.workspace_provider._git_mirror_git import _pack_files, create_bare_mirror
from sase.workspace_provider._git_mirror_store import mirror_path_for_key
from sase.workspace_provider.git_mirror import (
    ExternalGitSource,
    MirrorUnavailable,
    _mirror_store_key,
)
from tests.sdd_store._helpers import (
    clone,
    commit_all,
    git,
    init_bare_repo,
    init_git_identity,
)


@pytest.fixture
def cache_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "xdg-cache"
    monkeypatch.setenv("XDG_CACHE_HOME", str(home))
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    monkeypatch.setenv("SASE_TMPDIR", str(tmp_path / "sase-tmp"))
    return home


def _set_cache(monkeypatch: pytest.MonkeyPatch, enabled: bool) -> None:
    monkeypatch.setattr(
        "sase.workspace_provider.git_mirror.git_mirror_cache_enabled",
        lambda _host: enabled,
    )


def _record_sdd_clones(
    monkeypatch: pytest.MonkeyPatch,
    telemetry: list[dict[str, Any]] | None = None,
) -> list[list[str]]:
    from sase.sdd import _commit

    commands: list[list[str]] = []
    original = _commit.run_sdd_git

    def record(args: list[str], **kwargs: Any):
        if args and args[0] == "clone":
            commands.append(args)
            if telemetry is not None:
                telemetry.append(dict(kwargs.get("telemetry") or {}))
        return original(args, **kwargs)

    monkeypatch.setattr("sase.sdd._commit.run_sdd_git", record)
    return commands


def _record_telemetry(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    monkeypatch.setattr("sase.logs.log_tui_git_operation", records.append)
    return records


def _research_remote(tmp_path: Path) -> tuple[Path, Path, str]:
    """Return ``(remote, primary, remote_head)`` with a pushed initial commit."""

    remote = tmp_path / "research.git"
    primary = tmp_path / "primary-research"
    init_bare_repo(remote)
    clone(remote, primary)
    (primary / "README.md").write_text("initial\n", encoding="utf-8")
    commit_all(primary, "Initialize research")
    git(["push", "-u", "origin", "main"], primary)
    git(["tag", "v1"], primary)
    git(["push", "origin", "v1"], primary)
    head = git(["rev-parse", "HEAD"], primary).stdout.strip()
    return remote, primary, head


def _workspace_target(tmp_path: Path, role: str = "research") -> Path:
    return tmp_path / "workspace_10" / "sase" / "repos" / role


def _local_mirror(cache_home: Path, remote: Path) -> Path:
    source, scheme = _research_git_source(str(remote), 30.0)
    root = cache_home / "sase" / "git-mirrors" / "v1"
    return mirror_path_for_key(root, _mirror_store_key(source, scheme))


def _object_inodes(repo: Path) -> set[int]:
    git_dir = repo if (repo / "objects").is_dir() else repo / ".git"
    objects = git_dir / "objects"
    return {
        path.stat().st_ino
        for path in objects.rglob("*")
        if path.is_file() and path.relative_to(objects).parts[0] != "info"
    }


def _refs(repo: Path) -> set[str]:
    out = git(["for-each-ref", "--format=%(refname)"], repo).stdout
    return {line for line in out.splitlines() if line}


def _materialize(
    primary: Path,
    target: Path,
    remote: Path,
    admission: CloneAdmission | None = None,
) -> str:
    return materialize_linked_repo_workspace(
        primary_dir=str(primary),
        workspace_dir=str(target),
        workspace_num=10,
        expected_remote_url=str(remote),
        admission=admission,
    )


def _admission(tmp_path: Path, target: Path, *, floor: int = 0) -> CloneAdmission:
    return CloneAdmission(
        host_primary_dir=str(tmp_path / "workspace_10"),
        workspace_num=10,
        repo_role="research",
        target=target,
        floor_bytes=floor,
        reuse=False,
    )


def _assert_standalone_clone(target: Path, remote: Path, head: str) -> None:
    assert git(["rev-parse", "HEAD"], target).stdout.strip() == head
    assert git(["remote", "get-url", "origin"], target).stdout.strip() == str(remote)
    assert not (target / ".git" / "objects" / "info" / "alternates").exists()
    assert git(["status", "--porcelain"], target).stdout == ""
    git(["fsck", "--full"], target)


def test_research_open_with_cache_on_serves_hardlinked_clone(
    tmp_path: Path, cache_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, primary, head = _research_remote(tmp_path)
    target = _workspace_target(tmp_path)
    _set_cache(monkeypatch, True)
    commands = _record_sdd_clones(monkeypatch)
    telemetry = _record_telemetry(monkeypatch)

    assert _materialize(primary, target, remote) == str(target.resolve())

    assert commands == []
    _assert_standalone_clone(target, remote, head)
    mirror = _local_mirror(cache_home, remote)
    assert (mirror / "HEAD").is_file()
    mirror_inodes = _object_inodes(mirror)
    assert mirror_inodes and mirror_inodes == _object_inodes(target)
    assert git(["config", "gc.auto"], target).stdout.strip() == "0"
    assert git(["config", "maintenance.auto"], target).stdout.strip() == "false"
    assert git(["rev-parse", "v1"], target).stdout.strip() == head
    mirror_records = [r for r in telemetry if r["operation"] == "sdd.clone.git_mirror"]
    assert len(mirror_records) == 1
    assert mirror_records[0]["status"] == "ok"
    assert mirror_records[0]["git_mirror_used"] is True
    assert mirror_records[0]["sdd_store_path"] == str(target.resolve())


def test_research_open_with_cache_off_keeps_reference_dissociate(
    tmp_path: Path, cache_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, primary, head = _research_remote(tmp_path)
    target = _workspace_target(tmp_path)
    _set_cache(monkeypatch, False)
    attempts: list[dict[str, Any]] = []
    commands = _record_sdd_clones(monkeypatch, attempts)
    telemetry = _record_telemetry(monkeypatch)

    _materialize(primary, target, remote)

    assert len(commands) == 1
    assert commands[0][:4] == [
        "clone",
        "--reference-if-able",
        str(primary),
        "--dissociate",
    ]
    _assert_standalone_clone(target, remote, head)
    assert not cache_home.exists()
    assert all(r["operation"] != "sdd.clone.git_mirror" for r in telemetry)
    assert [a["git_mirror_used"] for a in attempts] == [False]
    assert attempts[0]["reference_repo_used"] is True


def test_primary_seed_prunes_primary_only_refs(
    tmp_path: Path, cache_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, primary, _ = _research_remote(tmp_path)
    writer = tmp_path / "writer"
    clone(remote, writer)
    (writer / "README.md").write_text("authoritative remote\n", encoding="utf-8")
    commit_all(writer, "Advance research remote")
    git(["push"], writer)
    remote_head = git(["rev-parse", "HEAD"], writer).stdout.strip()

    (primary / "local.txt").write_text("primary only\n", encoding="utf-8")
    commit_all(primary, "Unpushed primary-only research")
    primary_only = git(["rev-parse", "HEAD"], primary).stdout.strip()
    git(["branch", "primary-only"], primary)
    git(["tag", "primary-tag"], primary)
    git(["repack", "-ad"], primary)
    primary_packs = {path.stat().st_ino for path in _pack_files(primary)}
    assert primary_packs
    target = _workspace_target(tmp_path)
    _set_cache(monkeypatch, True)
    commands = _record_sdd_clones(monkeypatch)

    _materialize(primary, target, remote)

    assert commands == []
    mirror = _local_mirror(cache_home, remote)
    mirror_packs = {path.stat().st_ino for path in _pack_files(mirror)}
    assert primary_packs & mirror_packs, "cold mirror should hardlink the seed"
    assert _refs(mirror) == {"refs/heads/main", "refs/tags/v1"}
    assert git(["rev-parse", "main"], mirror).stdout.strip() == remote_head
    _assert_standalone_clone(target, remote, remote_head)
    assert "refs/remotes/origin/primary-only" not in _refs(target)
    assert "refs/tags/primary-tag" not in _refs(target)
    reachable = git(["rev-list", "--all"], target).stdout.splitlines()
    assert primary_only not in reachable


def test_missing_primary_cold_creates_mirror_from_remote(
    tmp_path: Path, cache_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, primary, head = _research_remote(tmp_path)
    missing = tmp_path / "missing-primary"
    target = _workspace_target(tmp_path)
    _set_cache(monkeypatch, True)
    commands = _record_sdd_clones(monkeypatch)

    _materialize(missing, target, remote)

    assert commands == []
    assert (_local_mirror(cache_home, remote) / "HEAD").is_file()
    _assert_standalone_clone(target, remote, head)


def test_seed_with_alternates_is_rejected(tmp_path: Path) -> None:
    remote, primary, head = _research_remote(tmp_path)
    borrower = tmp_path / "borrower"
    git(["clone", "--shared", "-q", str(remote), str(borrower)], tmp_path)
    assert (borrower / ".git" / "objects" / "info" / "alternates").is_file()
    mirror = tmp_path / "mirror.git"

    assert create_bare_mirror(mirror, [str(remote)], 30.0, seed=borrower) == str(remote)

    assert not (mirror / "objects" / "info" / "alternates").exists()
    assert git(["rev-parse", "main"], mirror).stdout.strip() == head
    git(["fsck", "--full"], mirror)


def test_warm_research_open_refetches_remote(
    tmp_path: Path, cache_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, primary, _ = _research_remote(tmp_path)
    _set_cache(monkeypatch, True)
    _materialize(primary, _workspace_target(tmp_path), remote)
    writer = tmp_path / "writer"
    clone(remote, writer)
    (writer / "README.md").write_text("second\n", encoding="utf-8")
    commit_all(writer, "Second research commit")
    git(["push"], writer)
    git(["push", "origin", ":refs/tags/v1"], writer)
    new_head = git(["rev-parse", "HEAD"], writer).stdout.strip()
    second = tmp_path / "workspace_11" / "sase" / "repos" / "research"

    materialize_linked_repo_workspace(
        primary_dir=str(primary),
        workspace_dir=str(second),
        workspace_num=11,
        expected_remote_url=str(remote),
    )

    _assert_standalone_clone(second, remote, new_head)
    assert "refs/tags/v1" not in _refs(second)


def test_mirror_failure_falls_back_to_reference_clone(
    tmp_path: Path, cache_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, primary, head = _research_remote(tmp_path)
    target = _workspace_target(tmp_path)
    _set_cache(monkeypatch, True)

    def unavailable(*_args: Any, **_kwargs: Any) -> None:
        raise MirrorUnavailable("cache root offline")

    monkeypatch.setattr(
        "sase.workspace_provider.git_mirror.clone_from_mirror", unavailable
    )
    commands = _record_sdd_clones(monkeypatch)
    telemetry = _record_telemetry(monkeypatch)

    _materialize(primary, target, remote)

    assert len(commands) == 1 and "--dissociate" in commands[0]
    _assert_standalone_clone(target, remote, head)
    mirror_record = next(
        r for r in telemetry if r["operation"] == "sdd.clone.git_mirror"
    )
    assert mirror_record["status"] == "fallback"
    assert mirror_record["git_mirror_used"] is False
    assert "cache root offline" in mirror_record["git_mirror_fallback_reason"]


@pytest.mark.parametrize("staged", [False, True], ids=["launch", "admitted-open"])
def test_remote_cutover_serves_new_remote_from_mirror(
    tmp_path: Path,
    cache_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    staged: bool,
) -> None:
    remote, primary, head = _research_remote(tmp_path)
    target = _workspace_target(tmp_path)
    old_remote = tmp_path / "old-research.git"
    init_bare_repo(old_remote)
    target.mkdir(parents=True)
    git(["init", "-q", "-b", "main"], target)
    init_git_identity(target)
    git(["remote", "add", "origin", str(old_remote)], target)
    (target / "stale.txt").write_text("old remote\n", encoding="utf-8")
    commit_all(target, "Stale research checkout")
    _set_cache(monkeypatch, True)
    commands = _record_sdd_clones(monkeypatch)
    admission = _admission(tmp_path, target) if staged else None

    _materialize(primary, target, remote, admission)

    assert commands == []
    assert not (target / "stale.txt").exists()
    _assert_standalone_clone(target, remote, head)
    assert (_local_mirror(cache_home, remote) / "HEAD").is_file()


def test_mirror_root_floor_refusal_never_falls_back(
    tmp_path: Path, cache_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote, primary, _ = _research_remote(tmp_path)
    target = _workspace_target(tmp_path)
    mirror_root = cache_home / "sase" / "git-mirrors" / "v1"
    mirror_root.mkdir(parents=True)
    _set_cache(monkeypatch, True)
    commands = _record_sdd_clones(monkeypatch)

    def statvfs(path: str | Path) -> SimpleNamespace:
        low = Path(path).is_relative_to(cache_home)
        return SimpleNamespace(f_bavail=99 if low else 1000, f_frsize=1)

    monkeypatch.setattr(clone_admission, "statvfs", statvfs)

    with pytest.raises(CloneAdmissionError, match="available 99 bytes"):
        _materialize(primary, target, remote, _admission(tmp_path, target, floor=100))

    assert commands == []
    assert not target.exists()
    assert list(mirror_root.iterdir()) == []


@pytest.mark.parametrize("role", ["plans", "beads"])
def test_other_sdd_roles_keep_reference_dissociate(
    tmp_path: Path, cache_home: Path, monkeypatch: pytest.MonkeyPatch, role: str
) -> None:
    remote, primary, head = _research_remote(tmp_path)
    target = _workspace_target(tmp_path, role)
    _set_cache(monkeypatch, True)
    commands = _record_sdd_clones(monkeypatch)

    _materialize(primary, target, remote)

    assert len(commands) == 1
    assert commands[0][:4] == [
        "clone",
        "--reference-if-able",
        str(primary),
        "--dissociate",
    ]
    _assert_standalone_clone(target, remote, head)
    assert not cache_home.exists()


def test_github_research_remote_shares_the_gh_open_key() -> None:
    gh_source = ExternalGitSource(
        canonical_name="gh:acme/widget",
        host="github.com",
        owner="acme",
        name="widget",
        transport_urls=("git@github.com:acme/widget.git",),
        timeout=30.0,
    )
    for url in ("git@github.com:Acme/Widget.git", "ssh://git@github.com/acme/widget"):
        source, scheme = _research_git_source(url, 30.0)
        assert scheme == "gh"
        assert _mirror_store_key(source, scheme) == _mirror_store_key(gh_source, "gh")
    assert _mirror_store_key(gh_source, "gh") == "v1/github/github.com/acme/widget.git"


def test_unmirrorable_research_remotes_are_rejected() -> None:
    for url in ("relative/research.git", "file:///srv/research.git"):
        with pytest.raises(MirrorUnavailable):
            _research_git_source(url, 30.0)
    with pytest.raises(MirrorUnavailable):
        _research_git_source("git@gitlab.com:group/sub/research.git", 30.0)
