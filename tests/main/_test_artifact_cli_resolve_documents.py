"""Document resolution, fetch deduplication, and remote branch tests."""

from __future__ import annotations

from pathlib import Path
import subprocess

from tests.main._artifact_cli_resolve_helpers import (
    Project,
    git,
    git_runner,
    make_resolver,
    remote_and_clone,
    sidecar_store,
)


def _clone_without_origin_head(clone: Path) -> None:
    git(clone, "remote", "set-head", "origin", "-d")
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


def test_resolve_fetches_stale_clone_and_pins_document_to_verified_commit(
    tmp_path: Path,
) -> None:
    remote, clone, _old_sha = remote_and_clone(tmp_path, with_document=False)
    work = tmp_path / "work"
    (work / "2026").mkdir()
    (work / "2026/report.md").write_text("new report\n", encoding="utf-8")
    git(work, "add", ".")
    git(work, "commit", "-m", "Add report")
    new_sha = git(work, "rev-parse", "HEAD")
    git(work, "push", "origin", "main")

    project = Project("demo", "Demo", tmp_path)
    resolver = make_resolver(
        {"demo": project},
        {"demo": sidecar_store(clone, remote)},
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
    remote, clone, _sha = remote_and_clone(tmp_path, with_document=False)

    def fail_fetch(
        cwd: Path, args: list[str], *, network: bool = False, **kwargs: object
    ):
        if network:
            return subprocess.CompletedProcess(args, 1, "", "offline")
        return git_runner(cwd, args, network=False, **kwargs)

    project = Project("demo", "Demo", tmp_path)
    resolver = make_resolver(
        {"demo": project},
        {"demo": sidecar_store(clone, remote)},
        git_runner=fail_fetch,
    )
    result = resolver.resolve("demo", ["research:2026/missing.md", "ordinary prose"])

    assert result["items"][0]["status"] == "unverified"
    assert result["items"][0]["reason"] == "fetch_failed"
    assert result["items"][1]["status"] == "text"


def test_resolve_links_document_without_origin_head(tmp_path: Path) -> None:
    remote, clone, sha = remote_and_clone(tmp_path, with_document=True)
    _clone_without_origin_head(clone)
    project = Project("demo", "Demo", tmp_path)
    resolver = make_resolver({"demo": project}, {"demo": sidecar_store(clone, remote)})
    item = resolver.resolve("demo", ["research:2026/report.md"])["items"][0]
    assert item["status"] == "linked", item
    assert item["revision"] == sha
    assert item["pinned"] is True


def test_resolve_missing_absent_path_without_origin_head(tmp_path: Path) -> None:
    remote, clone, _sha = remote_and_clone(tmp_path, with_document=True)
    _clone_without_origin_head(clone)
    project = Project("demo", "Demo", tmp_path)
    resolver = make_resolver({"demo": project}, {"demo": sidecar_store(clone, remote)})
    item = resolver.resolve("demo", ["research:2026/definitely-not-here.md"])["items"][
        0
    ]
    assert item["status"] == "missing", item
    assert item["reason"] == "absent"


def test_resolve_unverified_without_usable_origin_branch(tmp_path: Path) -> None:
    remote, clone, _sha = remote_and_clone(tmp_path, with_document=True)
    git(clone, "remote", "set-head", "origin", "-d")
    for ref in subprocess.run(
        ["git", "for-each-ref", "--format=%(refname)", "refs/remotes/origin"],
        cwd=clone,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines():
        ref = ref.strip()
        if ref:
            git(clone, "update-ref", "-d", ref)
    project = Project("demo", "Demo", tmp_path)
    resolver = make_resolver({"demo": project}, {"demo": sidecar_store(clone, remote)})
    item = resolver.resolve("demo", ["research:2026/report.md"])["items"][0]
    assert item["status"] == "unverified", item
    assert item["reason"] == "no_remote_tip"


def test_resolve_fetches_each_clone_at_most_once(tmp_path: Path) -> None:
    remote, clone, _old = remote_and_clone(tmp_path, with_document=True)
    work = tmp_path / "work"
    (work / "2026").mkdir(exist_ok=True)
    for name in ("one.md", "two.md"):
        (work / "2026" / name).write_text("new\n", encoding="utf-8")
    git(work, "add", ".")
    git(work, "commit", "-m", "Add two")
    git(work, "push", "origin", "main")
    fetches: list[Path] = []
    orig = git_runner

    def counting(
        cwd: Path, args: list[str], *, network: bool = False, **kwargs: object
    ):
        if network and args[:2] == ["fetch", "--no-tags"]:
            fetches.append(Path(cwd))
        return orig(cwd, args, network=network, **kwargs)

    project = Project("demo", "Demo", tmp_path)
    resolver = make_resolver(
        {"demo": project},
        {"demo": sidecar_store(clone, remote)},
        git_runner=counting,
    )
    result = resolver.resolve("demo", ["research:2026/one.md", "research:2026/two.md"])[
        "items"
    ]
    assert [item["status"] for item in result] == ["linked", "linked"]
    assert sorted({str(p) for p in fetches}) == [str(clone)]
    assert len(fetches) == 1
