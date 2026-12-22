"""Tests for read-only evidence resolution."""

from __future__ import annotations

import argparse
import time
from dataclasses import dataclass
from pathlib import Path
import subprocess
from types import SimpleNamespace

from sase.sdd._git_config import SddGitCommandTimeout

from sase.artifact_cli.resolve import handle_resolve
from sase.main.parser import create_parser
from sase.project_display_names import ProjectDisplaySnapshot, ProjectRefDisplaySnapshot
from sase.repo_inventory import RepoRecord
from sase.sdd.evidence_resolution import _EvidenceResolver
from sase.sdd.store import SddStore


@dataclass(frozen=True)
class _Project:
    key: str
    label: str
    workspace: Path | None
    enabled: bool = True


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


def _git_runner(
    cwd: Path,
    args: list[str],
    *,
    network: bool = False,
    **_kwargs: object,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        timeout=5 if network else None,
    )


def _remote_and_clone(tmp_path: Path, *, with_document: bool) -> tuple[Path, Path, str]:
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    clone = tmp_path / "clone"
    remote.mkdir()
    subprocess.run(
        ["git", "init", "--bare", "--initial-branch=main", str(remote)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "init", "--initial-branch=main", str(work)],
        check=True,
        capture_output=True,
    )
    _git(work, "config", "user.name", "Evidence Test")
    _git(work, "config", "user.email", "evidence@example.invalid")
    (work / "README.md").write_text("base\n", encoding="utf-8")
    if with_document:
        (work / "2026").mkdir()
        (work / "2026/report.md").write_text("report\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-m", "Initial")
    sha = _git(work, "rev-parse", "HEAD")
    _git(work, "remote", "add", "origin", str(remote))
    _git(work, "push", "-u", "origin", "main")
    subprocess.run(
        ["git", "clone", str(remote), str(clone)], check=True, capture_output=True
    )
    _git(clone, "remote", "set-head", "origin", "main")
    return remote, clone, sha


def _resolver(
    project_specs: dict[str, _Project],
    stores: dict[str, SddStore],
    *,
    inventories: dict[str, tuple[RepoRecord, ...]] | None = None,
    git_runner=_git_runner,
) -> _EvidenceResolver:
    display = ProjectRefDisplaySnapshot(
        display_snapshot=ProjectDisplaySnapshot(
            {key: project.label for key, project in project_specs.items()}
        )
    )

    def load_store(workspace: Path, _workspace_num: int) -> SddStore:
        key = next(
            key
            for key, project in project_specs.items()
            if project.workspace == workspace
        )
        return stores[key]

    def load_inventory(*, project: str) -> SimpleNamespace:
        return SimpleNamespace(records=(inventories or {}).get(project, ()))

    return _EvidenceResolver(
        project_specs,
        display,
        timeout=2,
        git_runner=git_runner,
        store_loader=load_store,
        inventory_loader=load_inventory,
    )


def _sidecar_store(root: Path, remote: Path) -> SddStore:
    return SddStore(
        storage="sidecar_repos",
        sdd_dir=root,
        repo_root=root,
        provider="github",
        sidecar_dirs={"research": root},
        sidecar_remote_urls={
            "research": "https://github.com/example/demo--research.git"
        },
    )


def test_resolve_fetches_stale_clone_and_pins_document_to_verified_commit(
    tmp_path: Path,
) -> None:
    remote, clone, _old_sha = _remote_and_clone(tmp_path, with_document=False)
    work = tmp_path / "work"
    (work / "2026").mkdir()
    (work / "2026/report.md").write_text("new report\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-m", "Add report")
    new_sha = _git(work, "rev-parse", "HEAD")
    _git(work, "push", "origin", "main")

    project = _Project("demo", "Demo", tmp_path)
    resolver = _resolver(
        {"demo": project},
        {"demo": _sidecar_store(clone, remote)},
    )
    result = resolver.resolve("demo", ["research:2026/report.md"])
    item = result["items"][0]

    assert item["status"] == "linked", item
    assert item["revision"] == new_sha
    assert item["pinned"] is True
    assert item["url"] == (
        f"https://github.com/example/demo--research/blob/{new_sha}/2026/report.md"
    )


def test_resolve_reports_fetch_failure_without_failing_batch(tmp_path: Path) -> None:
    remote, clone, _sha = _remote_and_clone(tmp_path, with_document=False)

    def fail_fetch(
        cwd: Path, args: list[str], *, network: bool = False, **kwargs: object
    ):
        if network:
            return subprocess.CompletedProcess(args, 1, "", "offline")
        return _git_runner(cwd, args, network=False, **kwargs)

    project = _Project("demo", "Demo", tmp_path)
    resolver = _resolver(
        {"demo": project},
        {"demo": _sidecar_store(clone, remote)},
        git_runner=fail_fetch,
    )
    result = resolver.resolve("demo", ["research:2026/missing.md", "ordinary prose"])

    assert result["items"][0]["status"] == "unverified"
    assert result["items"][0]["reason"] == "fetch_failed"
    assert result["items"][1]["status"] == "text"


def test_resolve_uses_project_prefix_and_links_unique_cross_project_hit(
    tmp_path: Path,
) -> None:
    demo_root = tmp_path / "demo-base"
    demo_root.mkdir()
    demo_remote, demo_clone, _ = _remote_and_clone(demo_root, with_document=False)
    other_root = tmp_path / "other"
    other_root.mkdir()
    remote, clone, _sha = _remote_and_clone(other_root, with_document=True)
    demo = _Project("demo", "Demo", tmp_path / "demo")
    other = _Project("other", "Other Project", tmp_path / "other-workspace")
    resolver = _resolver(
        {"demo": demo, "other": other},
        {
            "demo": _sidecar_store(demo_clone, demo_remote),
            "other": _sidecar_store(clone, remote),
        },
    )

    result = resolver.resolve("demo", ["research:2026/report.md"])["items"][0]
    prefixed = resolver.resolve("demo", ["Other Project research:2026/report.md"])[
        "items"
    ][0]

    assert result["status"] == "linked_other"
    assert result["project"] == "other"
    assert prefixed["status"] == "linked"
    assert prefixed["project"] == "other"


def test_resolve_marks_ambiguous_cross_project_hits_missing(tmp_path: Path) -> None:
    demo_root = tmp_path / "demo-base"
    demo_root.mkdir()
    demo_remote, demo_clone, _ = _remote_and_clone(demo_root, with_document=False)
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    first_root.mkdir()
    second_root.mkdir()
    first_remote, first_clone, _ = _remote_and_clone(first_root, with_document=True)
    second_remote, second_clone, _ = _remote_and_clone(second_root, with_document=True)
    demo = _Project("demo", "Demo", tmp_path / "demo")
    first = _Project("first", "First", tmp_path / "first-workspace")
    second = _Project("second", "Second", tmp_path / "second-workspace")
    resolver = _resolver(
        {"demo": demo, "first": first, "second": second},
        {
            "demo": _sidecar_store(demo_clone, demo_remote),
            "first": _sidecar_store(first_clone, first_remote),
            "second": _sidecar_store(second_clone, second_remote),
        },
    )

    result = resolver.resolve("demo", ["research:2026/report.md"])["items"][0]

    assert result["status"] == "missing"
    assert result["reason"] == "ambiguous"
    assert result["url"] is None


def test_resolve_ignores_cross_project_store_without_hosted_remote(
    tmp_path: Path,
) -> None:
    demo_root = tmp_path / "demo-base"
    demo_root.mkdir()
    demo_remote, demo_clone, _ = _remote_and_clone(demo_root, with_document=False)
    demo = _Project("demo", "Demo", tmp_path / "demo")
    other = _Project("other", "Other", tmp_path / "other")
    resolver = _resolver(
        {"demo": demo, "other": other},
        {
            "demo": _sidecar_store(demo_clone, demo_remote),
            "other": SddStore(
                storage="local",
                sdd_dir=tmp_path / "local-store",
                repo_root=tmp_path / "local-store",
            ),
        },
    )

    result = resolver.resolve("demo", ["research:2026/report.md"])["items"][0]

    assert result["status"] == "missing"
    assert result["reason"] == "absent"


def test_resolve_classifies_local_only_text_and_short_sha(tmp_path: Path) -> None:
    project = _Project("demo", "Demo", tmp_path)
    resolver = _resolver({"demo": project}, {})
    at_ref = "@file:explicit:0123456789abcdef01234567"

    items = resolver.resolve(
        "demo",
        [
            "file:explicit:0123456789abcdef01234567",
            at_ref,
            "https://github.com/example/demo/blob/main/file.md",
            "ordinary prose",
            "abcdef0",
            "a" * 40,
            "@research:2026/report.md#Lbad",
        ],
    )["items"]

    assert [item["status"] for item in items] == [
        "local_only",
        "local_only",
        "text",
        "text",
        "text",
        "missing",
        "text",
    ]
    assert items[0]["target"] == "none"
    assert items[0]["url"] is None
    assert items[1]["span"] == [1, len(at_ref)]


def test_resolve_links_remote_commit_and_leaves_unpushed_commit_unverified(
    tmp_path: Path,
) -> None:
    remote, clone, pushed_sha = _remote_and_clone(tmp_path, with_document=False)
    _git(clone, "config", "user.name", "Evidence Test")
    _git(clone, "config", "user.email", "evidence@example.invalid")
    (clone / "local.txt").write_text("local\n", encoding="utf-8")
    _git(clone, "add", ".")
    _git(clone, "commit", "-m", "Local only")
    local_sha = _git(clone, "rev-parse", "HEAD")
    record = RepoRecord(
        name="demo",
        kind="linked",
        project="Demo",
        project_key="demo",
        path=str(clone),
        exists=True,
        auto_clone=False,
        description=None,
        source="test",
        env_name=None,
        remote_url="https://github.com/example/demo.git",
    )
    project = _Project("demo", "Demo", tmp_path)
    resolver = _resolver(
        {"demo": project},
        {},
        inventories={"demo": (record,)},
    )
    result = resolver.resolve("demo", [pushed_sha, local_sha])["items"]

    assert result[0]["status"] == "linked"
    assert result[0]["revision"] == pushed_sha
    assert result[0]["pinned"] is True
    assert result[1]["status"] == "unverified"
    assert result[1]["reason"] == "not_remote"
    assert result[1]["pinned"] is False
    assert result[1]["url"].endswith(f"/commit/{local_sha}")


def test_resolve_cli_parser_and_json_dispatch(
    monkeypatch,
    capsys,
) -> None:
    args = create_parser().parse_args(
        ["artifact", "resolve", "-p", "demo", "-t", "3", "-j", "--", "one", "two"]
    )
    assert args.project == "demo"
    assert args.timeout == 3
    assert args.items == ["one", "two"]
    monkeypatch.setattr(
        "sase.artifact_cli.resolve.resolve_evidence_items",
        lambda project, items, *, timeout: {
            "schema_version": 1,
            "project": project,
            "project_label": "Demo",
            "items": [
                {"index": index, "input": item, "status": "text"}
                for index, item in enumerate(items)
            ],
        },
    )

    assert handle_resolve(args) == 0
    assert '"schema_version": 1' in capsys.readouterr().out


def _clone_without_origin_head(clone: Path) -> None:
    _git(clone, "remote", "set-head", "origin", "-d")
    probe = subprocess.run(
        ["git", "symbolic-ref", "--quiet", "refs/remotes/origin/HEAD"],
        cwd=clone,
        capture_output=True,
        text=True,
    )
    assert probe.returncode != 0
    tip = subprocess.run(
        ["git", "rev-parse", "--verify", "refs/remotes/origin/main^{commit}"],
        cwd=clone,
        capture_output=True,
        text=True,
    )
    assert tip.returncode == 0


def test_resolve_links_document_without_origin_head(tmp_path: Path) -> None:
    remote, clone, sha = _remote_and_clone(tmp_path, with_document=True)
    _clone_without_origin_head(clone)
    project = _Project("demo", "Demo", tmp_path)
    resolver = _resolver({"demo": project}, {"demo": _sidecar_store(clone, remote)})
    item = resolver.resolve("demo", ["research:2026/report.md"])["items"][0]
    assert item["status"] == "linked", item
    assert item["revision"] == sha
    assert item["pinned"] is True


def test_resolve_missing_absent_path_without_origin_head(tmp_path: Path) -> None:
    remote, clone, _sha = _remote_and_clone(tmp_path, with_document=True)
    _clone_without_origin_head(clone)
    project = _Project("demo", "Demo", tmp_path)
    resolver = _resolver({"demo": project}, {"demo": _sidecar_store(clone, remote)})
    item = resolver.resolve("demo", ["research:2026/definitely-not-here.md"])["items"][
        0
    ]
    assert item["status"] == "missing", item
    assert item["reason"] == "absent"


def test_resolve_unverified_without_usable_origin_branch(tmp_path: Path) -> None:
    remote, clone, _sha = _remote_and_clone(tmp_path, with_document=True)
    _git(clone, "remote", "set-head", "origin", "-d")
    for ref in subprocess.run(
        ["git", "for-each-ref", "--format=%(refname)", "refs/remotes/origin"],
        cwd=clone,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines():
        ref = ref.strip()
        if ref:
            _git(clone, "update-ref", "-d", ref)
    project = _Project("demo", "Demo", tmp_path)
    resolver = _resolver({"demo": project}, {"demo": _sidecar_store(clone, remote)})
    item = resolver.resolve("demo", ["research:2026/report.md"])["items"][0]
    assert item["status"] == "unverified", item
    assert item["reason"] == "no_remote_tip"


def test_resolve_budget_exhausted_is_unverified(tmp_path: Path) -> None:
    remote, clone, sha = _remote_and_clone(tmp_path, with_document=True)

    def exhausted(
        cwd: Path, args: list[str], *, network: bool = False, **kwargs: object
    ):
        return subprocess.CompletedProcess(args, 128, "", "budget exhausted")

    project = _Project("demo", "Demo", tmp_path)
    resolver = _resolver(
        {"demo": project},
        {"demo": _sidecar_store(clone, remote)},
        inventories={
            "demo": (
                RepoRecord(
                    name="demo",
                    kind="linked",
                    project="Demo",
                    project_key="demo",
                    path=str(clone),
                    exists=True,
                    auto_clone=False,
                    description=None,
                    source="test",
                    env_name=None,
                    remote_url="https://github.com/example/demo.git",
                ),
            )
        },
        git_runner=exhausted,
    )
    doc = resolver.resolve("demo", ["research:2026/report.md"])["items"][0]
    assert doc["status"] == "unverified", doc
    commit = resolver.resolve("demo", [sha])["items"][0]
    assert commit["status"] == "unverified", commit
    assert commit["url"] is None


def test_resolve_timeout_is_unverified(tmp_path: Path) -> None:
    remote, clone, sha = _remote_and_clone(tmp_path, with_document=True)

    def raises(cwd: Path, args: list[str], *, network: bool = False, **kwargs: object):
        raise SddGitCommandTimeout("timed out")

    project = _Project("demo", "Demo", tmp_path)
    resolver = _resolver(
        {"demo": project},
        {"demo": _sidecar_store(clone, remote)},
        inventories={
            "demo": (
                RepoRecord(
                    name="demo",
                    kind="linked",
                    project="Demo",
                    project_key="demo",
                    path=str(clone),
                    exists=True,
                    auto_clone=False,
                    description=None,
                    source="test",
                    env_name=None,
                    remote_url="https://github.com/example/demo.git",
                ),
            )
        },
        git_runner=raises,
    )
    doc = resolver.resolve("demo", ["research:2026/report.md"])["items"][0]
    assert doc["status"] == "unverified", doc
    commit = resolver.resolve("demo", [sha])["items"][0]
    assert commit["status"] == "unverified", commit
    assert commit["url"] is None


def test_resolve_pushed_commit_with_no_network_call(tmp_path: Path) -> None:
    other_root = tmp_path / "other"
    other_root.mkdir()
    _remote, clone, sha = _remote_and_clone(other_root, with_document=False)
    network_calls: list[tuple[Path, list[str]]] = []

    def counting(
        cwd: Path, args: list[str], *, network: bool = False, **kwargs: object
    ):
        if network:
            network_calls.append((Path(cwd), list(args)))
        return _git_runner(cwd, args, network=network, **kwargs)

    demo = _Project("demo", "Demo", tmp_path / "demo")
    other = _Project("other", "Other", tmp_path / "other-ws")
    record = RepoRecord(
        name="other",
        kind="linked",
        project="Other",
        project_key="other",
        path=str(clone),
        exists=True,
        auto_clone=False,
        description=None,
        source="test",
        env_name=None,
        remote_url="https://github.com/example/other.git",
    )
    resolver = _resolver(
        {"demo": demo, "other": other},
        {},
        inventories={"demo": (), "other": (record,)},
        git_runner=counting,
    )
    item = resolver.resolve("demo", [sha])["items"][0]
    assert item["status"] == "linked_other", item
    assert item["project"] == "other"
    assert network_calls == []


def test_resolve_same_repo_two_projects_collapses_to_one(tmp_path: Path) -> None:
    base = tmp_path / "base"
    base.mkdir()
    _remote, first_clone, sha = _remote_and_clone(base, with_document=False)
    second_clone = tmp_path / "second-clone"
    subprocess.run(
        ["git", "clone", str(_remote), str(second_clone)],
        check=True,
        capture_output=True,
    )
    remote_url = "https://github.com/example/shared.git"
    demo = _Project("demo", "Demo", tmp_path / "demo")
    first = _Project("aaa", "AAA", tmp_path / "aaa-ws")
    second = _Project("zzz", "ZZZ", tmp_path / "zzz-ws")
    first_record = RepoRecord(
        name="shared",
        kind="primary",
        project="AAA",
        project_key="aaa",
        path=str(first_clone),
        exists=True,
        auto_clone=False,
        description=None,
        source="test",
        env_name=None,
        remote_url=remote_url,
    )
    second_record = RepoRecord(
        name="shared",
        kind="linked",
        project="ZZZ",
        project_key="zzz",
        path=str(second_clone),
        exists=True,
        auto_clone=False,
        description=None,
        source="test",
        env_name=None,
        remote_url=remote_url,
    )
    resolver = _resolver(
        {"demo": demo, "aaa": first, "zzz": second},
        {},
        inventories={"demo": (), "aaa": (first_record,), "zzz": (second_record,)},
    )
    item = resolver.resolve("demo", [sha])["items"][0]
    assert item["status"] == "linked_other", item
    assert item["project"] == "aaa"


def test_resolve_two_different_remotes_stays_ambiguous(tmp_path: Path) -> None:
    work = tmp_path / "work"
    subprocess.run(
        ["git", "init", "--initial-branch=main", str(work)],
        check=True,
        capture_output=True,
    )
    _git(work, "config", "user.name", "Evidence Test")
    _git(work, "config", "user.email", "evidence@example.invalid")
    (work / "README.md").write_text("base\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-m", "Initial")
    sha = _git(work, "rev-parse", "HEAD")
    remotes = []
    clones = []
    for name in ("one", "two"):
        remote = tmp_path / f"{name}.git"
        subprocess.run(
            ["git", "init", "--bare", "--initial-branch=main", str(remote)],
            check=True,
            capture_output=True,
        )
        _git(work, "remote", "add", name, str(remote))
        _git(work, "push", name, "main")
        clone = tmp_path / f"{name}-clone"
        subprocess.run(
            ["git", "clone", str(remote), str(clone)],
            check=True,
            capture_output=True,
        )
        remotes.append(remote)
        clones.append(clone)
    demo = _Project("demo", "Demo", tmp_path / "demo")
    first = _Project("first", "First", tmp_path / "first-ws")
    second = _Project("second", "Second", tmp_path / "second-ws")
    records = {}
    for key, clone, host in (
        ("first", clones[0], "one"),
        ("second", clones[1], "two"),
    ):
        records[key] = (
            RepoRecord(
                name=host,
                kind="linked",
                project=key.title(),
                project_key=key,
                path=str(clone),
                exists=True,
                auto_clone=False,
                description=None,
                source="test",
                env_name=None,
                remote_url=f"https://github.com/example/{host}.git",
            ),
        )
    records["demo"] = ()
    resolver = _resolver(
        {"demo": demo, "first": first, "second": second},
        {},
        inventories=records,
    )
    item = resolver.resolve("demo", [sha])["items"][0]
    assert item["status"] == "missing", item
    assert item["reason"] == "ambiguous"


def test_resolve_bead_after_slow_commit_is_still_linked(tmp_path: Path) -> None:
    remote, clone, sha = _remote_and_clone(tmp_path, with_document=False)
    record = RepoRecord(
        name="demo",
        kind="linked",
        project="Demo",
        project_key="demo",
        path=str(clone),
        exists=True,
        auto_clone=False,
        description=None,
        source="test",
        env_name=None,
        remote_url="https://github.com/example/demo.git",
    )
    project = _Project("demo", "Demo", tmp_path)

    def slow(cwd: Path, args: list[str], *, network: bool = False, **kwargs: object):
        op = kwargs.get("op", "")
        if op == "artifact.resolve.commit_local":
            time.sleep(
                0.2
            )  # sase-test-wait: simulate slow commit probe so the bead resolves after it
        return _git_runner(cwd, args, network=network, **kwargs)

    resolver = _resolver(
        {"demo": project},
        {},
        inventories={"demo": (record,)},
        git_runner=slow,
    )
    items = resolver.resolve("demo", [sha, "bead:some-bead"])["items"]
    assert items[0]["status"] == "linked", items[0]
    assert items[1]["status"] == "unverified", items[1]
    assert items[1]["reason"] == "no_hosted_url"


def test_resolve_fetches_each_clone_at_most_once(tmp_path: Path) -> None:
    remote, clone, _old = _remote_and_clone(tmp_path, with_document=True)
    work = tmp_path / "work"
    (work / "2026").mkdir(exist_ok=True)
    for name in ("one.md", "two.md"):
        (work / "2026" / name).write_text("new\n", encoding="utf-8")
    _git(work, "add", ".")
    _git(work, "commit", "-m", "Add two")
    _git(work, "push", "origin", "main")
    fetches: list[Path] = []
    orig = _git_runner

    def counting(
        cwd: Path, args: list[str], *, network: bool = False, **kwargs: object
    ):
        if network and args[:2] == ["fetch", "--no-tags"]:
            fetches.append(Path(cwd))
        return orig(cwd, args, network=network, **kwargs)

    project = _Project("demo", "Demo", tmp_path)
    resolver = _resolver(
        {"demo": project},
        {"demo": _sidecar_store(clone, remote)},
        git_runner=counting,
    )
    result = resolver.resolve("demo", ["research:2026/one.md", "research:2026/two.md"])[
        "items"
    ]
    assert [item["status"] for item in result] == ["linked", "linked"]
    assert sorted({str(p) for p in fetches}) == [str(clone)]
    assert len(fetches) == 1
