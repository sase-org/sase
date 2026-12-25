"""Commit, classification, error-handling, and CLI tests for resolve."""

from __future__ import annotations

from pathlib import Path
import subprocess
import time

from sase.artifact_cli.resolve import handle_resolve
from sase.main.parser import create_parser
from sase.repo_inventory import RepoRecord
from sase.sdd._git_config import SddGitCommandTimeout
from tests.main._artifact_cli_resolve_helpers import (
    Project,
    git,
    git_runner,
    make_resolver,
    remote_and_clone,
    sidecar_store,
)


def test_resolve_classifies_local_only_text_and_short_sha(tmp_path: Path) -> None:
    project = Project("demo", "Demo", tmp_path)
    resolver = make_resolver({"demo": project}, {})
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
    remote, clone, pushed_sha = remote_and_clone(tmp_path, with_document=False)
    git(clone, "config", "user.name", "Evidence Test")
    git(clone, "config", "user.email", "evidence@example.invalid")
    (clone / "local.txt").write_text("local\n", encoding="utf-8")
    git(clone, "add", ".")
    git(clone, "commit", "-m", "Local only")
    local_sha = git(clone, "rev-parse", "HEAD")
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
    project = Project("demo", "Demo", tmp_path)
    resolver = make_resolver(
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


def test_resolve_budget_exhausted_is_unverified(tmp_path: Path) -> None:
    remote, clone, sha = remote_and_clone(tmp_path, with_document=True)

    def exhausted(
        cwd: Path, args: list[str], *, network: bool = False, **kwargs: object
    ):
        return subprocess.CompletedProcess(args, 128, "", "budget exhausted")

    project = Project("demo", "Demo", tmp_path)
    resolver = make_resolver(
        {"demo": project},
        {"demo": sidecar_store(clone, remote)},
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
    remote, clone, sha = remote_and_clone(tmp_path, with_document=True)

    def raises(cwd: Path, args: list[str], *, network: bool = False, **kwargs: object):
        raise SddGitCommandTimeout("timed out")

    project = Project("demo", "Demo", tmp_path)
    resolver = make_resolver(
        {"demo": project},
        {"demo": sidecar_store(clone, remote)},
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
    _remote, clone, sha = remote_and_clone(other_root, with_document=False)
    network_calls: list[tuple[Path, list[str]]] = []

    def counting(
        cwd: Path, args: list[str], *, network: bool = False, **kwargs: object
    ):
        if network:
            network_calls.append((Path(cwd), list(args)))
        return git_runner(cwd, args, network=network, **kwargs)

    demo = Project("demo", "Demo", tmp_path / "demo")
    other = Project("other", "Other", tmp_path / "other-ws")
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
    resolver = make_resolver(
        {"demo": demo, "other": other},
        {},
        inventories={"demo": (), "other": (record,)},
        git_runner=counting,
    )
    item = resolver.resolve("demo", [sha])["items"][0]
    assert item["status"] == "linked_other", item
    assert item["project"] == "other"
    assert network_calls == []


def test_resolve_bead_after_slow_commit_is_still_linked(tmp_path: Path) -> None:
    remote, clone, sha = remote_and_clone(tmp_path, with_document=False)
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
    project = Project("demo", "Demo", tmp_path)

    def slow(cwd: Path, args: list[str], *, network: bool = False, **kwargs: object):
        op = kwargs.get("op", "")
        if op == "artifact.resolve.commit_local":
            time.sleep(0.2)  # sase-test-wait: the bead must resolve after this probe
        return git_runner(cwd, args, network=network, **kwargs)

    resolver = make_resolver(
        {"demo": project},
        {},
        inventories={"demo": (record,)},
        git_runner=slow,
    )
    items = resolver.resolve("demo", [sha, "bead:some-bead"])["items"]
    assert items[0]["status"] == "linked", items[0]
    assert items[1]["status"] == "unverified", items[1]
    assert items[1]["reason"] == "no_hosted_url"
