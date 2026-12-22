"""Scoped inventories bound and reuse their expensive git lookups."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
import subprocess

import pytest

from sase.agents_sync import inventory, repository_inspection
from sase.agents_sync.models import CommitRecord
from tests.agents_sync._inventory_scope_helpers import (
    EXTRA_SHA,
    IDENTITY,
    UNRELATED_SHA,
    attach_payloads,
    git_probe,
    install_records,
)
from tests.agents_sync.inventory_fixtures import (
    git_log,
    make_target,
    write_artifact,
)


def test_unrelated_population_does_not_increase_expensive_git_lookups(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("SASE_HOME", str(home))
    artifacts = home / "projects" / "proj" / "artifacts" / "ace-run"
    target = make_target(tmp_path)
    primary = target.primary_checkout
    selected = write_artifact(artifacts, "20260723120001", "foo.bar")
    attach_payloads(selected, commit_sha=EXTRA_SHA, cwd=primary)
    unrelated = tuple(
        write_artifact(artifacts, f"2026072313{index:04d}", f"other.n{index}")
        for index in range(80)
    )
    for artifact in unrelated:
        attach_payloads(artifact, commit_sha=UNRELATED_SHA, cwd=primary)
    install_records(monkeypatch, (selected, *unrelated))
    log = git_log(("foo.bar",))

    def _count(paths: tuple[Path, ...]) -> Counter[str]:
        install_records(monkeypatch, paths)
        probe = git_probe(
            primary,
            log,
            extra_commits={EXTRA_SHA: (9, "marker"), UNRELATED_SHA: (8, "unrelated")},
        )
        inventory.build_project_hood_inventory(
            target,
            IDENTITY,
            git_runner=probe.runner,
            requested_hoods={"foo"},
        )
        return probe.counts

    baseline = _count((selected,))
    grown = _count((selected, *unrelated))
    expensive = ("agents_sync.commit_record", "agents_sync.resolve_sha")
    assert all(grown[op] == baseline[op] for op in expensive)
    assert grown["agents_sync.v2_history"] == baseline["agents_sync.v2_history"] == 1


def test_repeated_marker_shas_and_root_aliases_share_one_lookup(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("SASE_HOME", str(home))
    artifacts = home / "projects" / "proj" / "artifacts" / "ace-run"
    target = make_target(tmp_path)
    primary = target.primary_checkout
    alias = tmp_path / "primary-alias"
    alias.symlink_to(primary)
    first = write_artifact(artifacts, "20260723120001", "foo.one")
    second = write_artifact(artifacts, "20260723120002", "foo.two")
    attach_payloads(first, commit_sha=EXTRA_SHA, cwd=primary)
    attach_payloads(second, commit_sha=EXTRA_SHA, cwd=alias)
    install_records(monkeypatch, (first, second))
    probe = git_probe(
        primary,
        git_log(("foo.one", "foo.two")),
        extra_commits={EXTRA_SHA: (9, "shared marker")},
    )
    result = inventory.build_project_hood_inventory(
        target,
        IDENTITY,
        git_runner=probe.runner,
        requested_hoods={"foo"},
    )

    assert {run.local_name for run in result.runs} == {"foo.one", "foo.two"}
    assert probe.counts["agents_sync.commit_record"] == 1
    assert probe.counts["agents_sync.resolve_sha"] == 1
    for run in result.runs:
        assert any(commit.sha == EXTRA_SHA for commit in run.commits)


def test_history_sha_is_reused_without_per_marker_git(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("SASE_HOME", str(home))
    artifacts = home / "projects" / "proj" / "artifacts" / "ace-run"
    target = make_target(tmp_path)
    selected = write_artifact(artifacts, "20260723120001", "foo.bar")
    history_sha = f"{1:040x}"
    attach_payloads(selected, commit_sha=history_sha, cwd=target.primary_checkout)
    install_records(monkeypatch, (selected,))
    probe = git_probe(target.primary_checkout, git_log(("foo.bar",)))
    result = inventory.build_project_hood_inventory(
        target,
        IDENTITY,
        git_runner=probe.runner,
        requested_hoods={"foo"},
    )

    assert result.runs[0].commits[0].sha == history_sha
    assert probe.counts["agents_sync.commit_record"] == 0
    assert probe.counts["agents_sync.resolve_sha"] == 0


def test_commit_record_reuses_known_and_cached_lookups(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    known = {"a" * 40: CommitRecord("a" * 40, "from history", 1)}
    cache: repository_inspection.CommitRecordCache = {}
    calls: list[str] = []

    def runner(
        _cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "",
    ) -> subprocess.CompletedProcess[str]:
        del network
        calls.append(op)
        if args[0] == "show":
            return subprocess.CompletedProcess(args, 0, "3\x00fresh", "")
        if args[0] == "rev-parse":
            return subprocess.CompletedProcess(args, 0, f"{EXTRA_SHA}\n", "")
        return subprocess.CompletedProcess(args, 1, "", "")

    reused = repository_inspection.commit_record(
        root, "a" * 40, runner, cache=cache, known=known
    )
    first = repository_inspection.commit_record(
        root, EXTRA_SHA, runner, cache=cache, known=known
    )
    second = repository_inspection.commit_record(
        root, EXTRA_SHA, runner, cache=cache, known=known
    )

    assert reused == known["a" * 40]
    assert first == second == CommitRecord(EXTRA_SHA, "fresh", 3)
    assert calls.count("agents_sync.commit_record") == 1
    assert calls.count("agents_sync.resolve_sha") == 1
