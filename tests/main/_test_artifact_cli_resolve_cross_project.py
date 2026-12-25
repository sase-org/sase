"""Cross-project discovery, prefix matching, and ambiguity tests."""

from __future__ import annotations

from pathlib import Path
import subprocess

from sase.repo_inventory import RepoRecord
from sase.sdd.store import SddStore
from tests.main._artifact_cli_resolve_helpers import (
    Project,
    git,
    make_resolver,
    remote_and_clone,
    sidecar_store,
)


def test_resolve_uses_project_prefix_and_links_unique_cross_project_hit(
    tmp_path: Path,
) -> None:
    demo_root = tmp_path / "demo-base"
    demo_root.mkdir()
    demo_remote, demo_clone, _ = remote_and_clone(demo_root, with_document=False)
    other_root = tmp_path / "other"
    other_root.mkdir()
    remote, clone, _sha = remote_and_clone(other_root, with_document=True)
    demo = Project("demo", "Demo", tmp_path / "demo")
    other = Project("other", "Other Project", tmp_path / "other-workspace")
    resolver = make_resolver(
        {"demo": demo, "other": other},
        {
            "demo": sidecar_store(demo_clone, demo_remote),
            "other": sidecar_store(clone, remote),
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
    demo_remote, demo_clone, _ = remote_and_clone(demo_root, with_document=False)
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    first_root.mkdir()
    second_root.mkdir()
    first_remote, first_clone, _ = remote_and_clone(first_root, with_document=True)
    second_remote, second_clone, _ = remote_and_clone(second_root, with_document=True)
    demo = Project("demo", "Demo", tmp_path / "demo")
    first = Project("first", "First", tmp_path / "first-workspace")
    second = Project("second", "Second", tmp_path / "second-workspace")
    resolver = make_resolver(
        {"demo": demo, "first": first, "second": second},
        {
            "demo": sidecar_store(demo_clone, demo_remote),
            "first": sidecar_store(first_clone, first_remote),
            "second": sidecar_store(second_clone, second_remote),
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
    demo_remote, demo_clone, _ = remote_and_clone(demo_root, with_document=False)
    demo = Project("demo", "Demo", tmp_path / "demo")
    other = Project("other", "Other", tmp_path / "other")
    resolver = make_resolver(
        {"demo": demo, "other": other},
        {
            "demo": sidecar_store(demo_clone, demo_remote),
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


def test_resolve_same_repo_two_projects_collapses_to_one(tmp_path: Path) -> None:
    base = tmp_path / "base"
    base.mkdir()
    _remote, first_clone, sha = remote_and_clone(base, with_document=False)
    second_clone = tmp_path / "second-clone"
    subprocess.run(
        ["git", "clone", str(_remote), str(second_clone)],
        check=True,
        capture_output=True,
    )
    remote_url = "https://github.com/example/shared.git"
    demo = Project("demo", "Demo", tmp_path / "demo")
    first = Project("aaa", "AAA", tmp_path / "aaa-ws")
    second = Project("zzz", "ZZZ", tmp_path / "zzz-ws")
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
    resolver = make_resolver(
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
    git(work, "config", "user.name", "Evidence Test")
    git(work, "config", "user.email", "evidence@example.invalid")
    (work / "README.md").write_text("base\n", encoding="utf-8")
    git(work, "add", ".")
    git(work, "commit", "-m", "Initial")
    sha = git(work, "rev-parse", "HEAD")
    remotes = []
    clones = []
    for name in ("one", "two"):
        remote = tmp_path / f"{name}.git"
        subprocess.run(
            ["git", "init", "--bare", "--initial-branch=main", str(remote)],
            check=True,
            capture_output=True,
        )
        git(work, "remote", "add", name, str(remote))
        git(work, "push", name, "main")
        clone = tmp_path / f"{name}-clone"
        subprocess.run(
            ["git", "clone", str(remote), str(clone)],
            check=True,
            capture_output=True,
        )
        remotes.append(remote)
        clones.append(clone)
    demo = Project("demo", "Demo", tmp_path / "demo")
    first = Project("first", "First", tmp_path / "first-ws")
    second = Project("second", "Second", tmp_path / "second-ws")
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
    resolver = make_resolver(
        {"demo": demo, "first": first, "second": second},
        {},
        inventories=records,
    )
    item = resolver.resolve("demo", [sha])["items"][0]
    assert item["status"] == "missing", item
    assert item["reason"] == "ambiguous"
