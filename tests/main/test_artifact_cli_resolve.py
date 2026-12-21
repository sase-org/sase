"""Tests for read-only evidence resolution."""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
import subprocess
from types import SimpleNamespace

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
