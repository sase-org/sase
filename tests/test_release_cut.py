"""plan, freeze and tag rules of the release_cut tool."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests._release_cut_tool_helpers import World, git, load_tool, make_world

pytestmark = pytest.mark.contract

BRANCH = "refs/heads/release/v1.1.0"
TAG = "refs/tags/v1.1.0"


@pytest.fixture(name="tool", scope="module")
def tool_fixture() -> ModuleType:
    return load_tool()


@pytest.fixture(name="world")
def world_fixture(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    # The tag command keeps the release notes for retries, even on failure.
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    return make_world(tmp_path)


def _report(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str], *argv: str
) -> dict[str, Any]:
    code = world.run(tool, *argv, "--json")
    report = json.loads(capsys.readouterr().out)
    assert code == (2 if report["problems"] else 0)
    return report


def _freeze(world: World, tool: ModuleType) -> str:
    sha = world.release
    assert world.run(tool, "freeze", "--expect", sha, "--execute") == 0
    return sha


def _rehearsed(world: World, tool: ModuleType) -> str:
    sha = _freeze(world, tool)
    world.add_run(100, "release/v1.1.0", sha)
    return sha


def test_plan_shows_the_release_pr_head(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    base = git(world.clone, "rev-parse", "master")
    world.land({"later.txt": "x\n"}, "feat: later")

    report = _report(world, tool, capsys, "plan")

    assert report["problems"] == []
    assert report["fields"]["version"] == "1.1.0 (after 1.0.0)"
    assert report["fields"]["commit"] == world.release
    assert report["fields"]["base"] == base
    assert report["fields"]["core"] == "0.5.0 (pin aaaaaaaaaa)"
    assert report["fields"]["unreleased"] == "2 commits"
    assert [line.split(" ", 1)[1] for line in report["lists"]["Left out"]] == [
        "feat: later"
    ]
    assert report["following"] == [
        f"tools/release_cut freeze --expect {world.release} --execute"
    ]


def test_plan_follows_the_release_forward(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = _freeze(world, tool)
    capsys.readouterr()
    assert "mode=rehearse" in _report(world, tool, capsys, "plan")["following"][0]

    world.add_run(100, "release/v1.1.0", sha)
    assert _report(world, tool, capsys, "plan")["following"] == [
        f"tools/release_cut tag --commit {sha}"
    ]


def test_plan_says_when_the_release_pr_is_stale(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    git(world.clone, "push", "-q", "origin", f"{world.release}:{TAG}")
    problems = _report(world, tool, capsys, "plan")["problems"]
    assert "still proposes 1.1.0, which is taken" in problems[0]
    assert "tag v1.1.0 already exists" in problems


@pytest.mark.parametrize(("limit", "blocked"), [(2, False), (1, True)])
def test_too_many_unreleased_commits_block(
    world: World,
    tool: ModuleType,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    limit: int,
    blocked: bool,
) -> None:
    facts = tool.build_candidate.__globals__
    assert facts["MAX_UNRELEASED"] == 500
    monkeypatch.setitem(facts, "MAX_UNRELEASED", limit)
    problems = _report(world, tool, capsys, "plan")["problems"]
    assert any("2 commits are unreleased" in item for item in problems) is blocked


def test_an_unpublished_core_blocks(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    world.core_issue = "the core pin is not in a published core: CORE_LAG(x)"
    assert _report(world, tool, capsys, "plan")["problems"] == [world.core_issue]
    assert world.run(tool, "freeze", "-e", world.release, "--execute") == 2
    assert BRANCH not in world.remote_refs()


def test_core_check_uses_the_builds_proof(
    tool: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> None:
    facts = tool.build_candidate.__globals__
    core, check = facts["core"], facts["core_problem"]
    files = [{"filename": "sase_core_rs-0.5.0.tar.gz"}]
    workflow = "env:\n  EXPECTED_DIST_SUFFIXES: |\n    .tar.gz\n"
    monkeypatch.setattr(core, "prove_containment", lambda _pin, _version: None)
    monkeypatch.setattr(core, "github_workflow_text", lambda _version: workflow)
    monkeypatch.setattr(
        core, "fetch_pypi_metadata", lambda: {"releases": {"0.5.0": files}}
    )
    assert check("a" * 40, "0.5.0") == ""
    assert "not completely published" in check("a" * 40, "0.6.0")

    def lag(pin: str, version: str) -> None:
        raise core.ContainmentLag(pin, version)

    monkeypatch.setattr(core, "prove_containment", lag)
    assert "not in a published core: CORE_LAG" in check("a" * 40, "0.5.0")


def test_a_release_without_its_copy_back_blocks_the_next(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    config = world.clone / "release-please-config.json"
    stale = config.read_text().replace(world.start, "b" * 40)
    world.land({"release-please-config.json": stale}, "chore: forget")
    world.propose("1.1.0")
    problems = _report(world, tool, capsys, "plan")["problems"]
    assert problems == [
        f"last-release-sha is bbbbbbbbbb, but v1.0.0 was frozen from "
        f"{world.start[:10]}; land its copy-back first"
    ]


def test_disagreeing_version_files_block(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    git(world.clone, "checkout", "-q", "pr")
    sha = world.commit({"uv.lock": ""}, "break the lock")
    problems = _report(world, tool, capsys, "plan", "-c", sha)["problems"]
    assert "uv.lock says None, but the release is 1.1.0" in problems
    assert any("has sase-core-rs None" in item for item in problems)


def test_a_picked_repair_gives_the_same_commit_every_time(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    repair = world.land({".github/workflows/release.yml": "name: Fixed\n"}, "fix: ci")
    warned = _report(world, tool, capsys, "plan")
    assert "older copy" in warned["warnings"][0]

    first = _report(world, tool, capsys, "plan", "--pick", repair)
    again = _report(world, tool, capsys, "freeze", "--pick", repair)
    sha = first["fields"]["commit"]
    assert sha == again["fields"]["commit"] != world.release
    assert first["warnings"] == [] and first["lists"]["Left out"] == []
    assert git(world.clone, "rev-parse", f"{sha}^") == world.release
    assert f"--pick {repair}" in first["following"][0]

    # A repair that the candidate already has is not picked twice.
    repeated = _report(world, tool, capsys, "plan", "-c", sha, "-p", repair)
    assert repeated["fields"]["commit"] == sha


def test_a_conflicting_or_unlanded_repair_is_refused(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    clash = world.land({"src/sase/__init__.py": '__version__ = "9"\n'}, "fix: clash")
    assert world.run(tool, "plan", "--pick", clash) == 2
    assert "conflicts in src/sase/__init__.py" in capsys.readouterr().err
    assert world.run(tool, "plan", "--pick", world.release) == 2
    assert "is not on master" in capsys.readouterr().err


def test_freeze_only_prints_without_execute(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    before = world.remote_refs()
    assert world.run(tool, "freeze") == 0
    assert "Nothing was changed" in capsys.readouterr().out
    assert world.remote_refs() == before


def test_freeze_pushes_only_the_approved_commit(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    assert world.run(tool, "freeze", "--execute") == 2
    assert world.run(tool, "freeze", "--expect", "c" * 40, "--execute") == 2
    assert "not the expected" in capsys.readouterr().err
    assert BRANCH not in world.remote_refs()

    sha = _freeze(world, tool)
    assert world.remote_refs()[BRANCH] == sha
    assert world.run(tool, "freeze", "--expect", sha, "--execute") == 2
    assert "already frozen" in capsys.readouterr().err

    world.land({"fix.txt": "x\n"}, "fix: real bug")
    retry = world.propose("1.1.0")
    _freeze(world, tool)
    refs = world.remote_refs()
    assert refs[BRANCH] == sha
    assert refs[f"{BRANCH}-2"] == retry


def test_tag_publishes_a_rehearsed_commit(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = _rehearsed(world, tool)
    assert world.run(tool, "tag", "--commit", sha) == 0
    assert world.writes == [] and TAG not in world.remote_refs()

    capsys.readouterr()
    report = _report(world, tool, capsys, "tag", "--commit", sha, "--execute")

    assert report["executed"] is True
    assert world.remote_refs()[TAG] == sha
    create, dispatch = world.writes
    assert create[:3] == ["release", "create", "v1.1.0"]
    assert {"--draft", "--verify-tag"} <= set(create)
    notes = Path(create[create.index("--notes-file") + 1]).read_text()
    assert notes == "## [1.1.0](x)\n\n* new things\n"
    assert dispatch[:3] == ["workflow", "run", "release.yml"]
    assert dispatch[-4:] == ["--ref", "v1.1.0", "-f", "mode=release"]
    assert report["fields"]["release run"].endswith("/900")


@pytest.mark.parametrize(
    ("branch", "green", "red", "ok"),
    [
        ("release/v1.1.0", ("qualify", "exercise"), ("visual-test",), True),
        ("release/v1.1.0", ("qualify",), ("exercise",), False),
        ("release/v1.1.0", ("exercise",), (), False),
        ("master", ("qualify", "exercise"), (), False),
    ],
)
def test_tag_needs_both_verdicts_on_the_frozen_branch(
    world: World,
    tool: ModuleType,
    capsys: pytest.CaptureFixture[str],
    branch: str,
    green: tuple[str, ...],
    red: tuple[str, ...],
    ok: bool,
) -> None:
    sha = _freeze(world, tool)
    capsys.readouterr()
    world.add_run(100, branch, sha, green=green, red=red)
    problems = _report(world, tool, capsys, "tag", "-c", sha)["problems"]
    assert problems == ([] if ok else [f"no green rehearsal for {sha}"])


def test_tag_ignores_a_rehearsal_of_another_commit(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = _freeze(world, tool)
    world.add_run(100, "release/v1.1.0", world.start)
    assert world.run(tool, "tag", "--commit", sha, "--execute") == 2
    assert f"no green rehearsal for {sha}" in capsys.readouterr().err
    assert TAG not in world.remote_refs()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"steward": "active"}, "the release steward is active"),
        ({"steward_active": 1}, "a release steward run is in_progress"),
        ({"releases": [{"tag_name": "v1.1.0"}]}, "already has a release for v1.1.0"),
        (
            {"pypi": {"https://pypi.org/pypi/sase/1.1.0/json": {"urls": []}}},
            "PyPI already has sase 1.1.0",
        ),
        ({"core_issue": "the core is not published"}, "the core is not published"),
    ],
)
def test_tag_refuses_and_changes_nothing(
    world: World,
    tool: ModuleType,
    capsys: pytest.CaptureFixture[str],
    change: dict[str, Any],
    message: str,
) -> None:
    sha = _rehearsed(world, tool)
    for name, value in change.items():
        setattr(world, name, value)
    assert world.run(tool, "tag", "--commit", sha, "--execute") == 2
    assert message in capsys.readouterr().err
    assert world.writes == [] and TAG not in world.remote_refs()


def test_tag_refuses_a_used_tag_or_a_short_sha(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = _rehearsed(world, tool)
    assert world.run(tool, "tag", "--commit", sha[:12]) == 2
    assert "full SHA" in capsys.readouterr().err
    git(world.clone, "push", "-q", "origin", f"{world.start}:{TAG}")
    assert world.run(tool, "tag", "--commit", sha, "--execute") == 2
    assert "tag v1.1.0 already exists" in capsys.readouterr().err
    assert world.remote_refs()[TAG] == world.start


def test_a_failure_after_the_tag_names_what_is_left(
    world: World, tool: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    sha = _rehearsed(world, tool)
    world.failing_write = "workflow"
    assert world.run(tool, "tag", "--commit", sha, "--execute") == 3
    error = capsys.readouterr().err
    assert "v1.1.0 is pushed" in error
    assert "gh workflow run release.yml" in error
    assert "gh release create" not in error
