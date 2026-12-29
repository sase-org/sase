"""copy-back and proof steps of the release_cut tool."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests._release_candidate_tool_helpers import containment_record
from tests._release_candidate_tool_helpers import load_tool as load_candidate_tool
from tests._release_cut_tool_helpers import World, git, load_tool, make_world

pytestmark = pytest.mark.contract

TAG = "refs/tags/v1.1.0"
WHEEL = "sase-1.1.0-py3-none-any.whl"
SDIST = "sase-1.1.0.tar.gz"
CONFIRMED = (
    "publish",
    "confirm-install (ubuntu-latest)",
    "confirm-install (macos-latest)",
    "confirm",
)


@pytest.fixture(name="tool", scope="module")
def tool_fixture() -> ModuleType:
    return load_tool()


@pytest.fixture(name="world")
def world_fixture(tmp_path: Path) -> World:
    world = make_world(tmp_path)
    git(world.clone, "push", "-q", "origin", f"{world.release}:{TAG}")
    return world


@pytest.fixture(name="commands")
def commands_fixture(
    tool: ModuleType, monkeypatch: pytest.MonkeyPatch
) -> list[tuple[list[str], dict[str, str]]]:
    """Record helper commands instead of running uv."""
    seen: list[tuple[list[str], dict[str, str]]] = []

    def fake(argv: Sequence[str], _cwd: Path, env: Mapping[str, str]) -> str:
        seen.append((list(argv), dict(env)))
        names = {"sase": "1.1.0", "sase-core-rs": "0.5.0"}
        return json.dumps(
            {
                "packages": [
                    {"name": name, "distribution_version": version}
                    for name, version in names.items()
                ]
            }
        )

    monkeypatch.setattr(tool, "_run_tool", fake)
    return seen


def _status(world: World) -> list[str]:
    lines = git(world.clone, "status", "--porcelain").splitlines()
    return sorted(line.split()[-1] for line in lines)


def test_copy_back_applies_the_release_and_moves_the_start(
    world: World, tool: ModuleType, commands: list[Any]
) -> None:
    base = git(world.clone, "rev-parse", "master")
    head = world.land({"later.txt": "x\n"}, "feat: later")

    assert world.run(tool, "copy-back", "--tag", "v1.1.0") == 0
    assert _status(world) == [] and commands == []

    assert world.run(tool, "copy-back", "--tag", "v1.1.0", "--execute") == 0
    assert _status(world) == [
        ".release-please-manifest.json",
        "CHANGELOG.md",
        "docs/overrides/generated/release_announce.html",
        "pyproject.toml",
        "release-please-config.json",
        "src/sase/__init__.py",
        "uv.lock",
    ]
    config = (world.clone / "release-please-config.json").read_text()
    assert config.count("last-release-sha") == 1
    assert json.loads(config)["last-release-sha"] == base
    assert git(world.clone, "rev-parse", "HEAD") == head
    assert git(world.clone, "diff", "--cached", "--name-only") == ""
    lock, render = commands
    assert lock == (["uv", "lock"], {"UV_DEFAULT_INDEX": "https://pypi.org/simple/"})
    assert render[0][1].endswith("tools/render_applicability")


def test_copy_back_adds_a_missing_start_after_the_bootstrap(tool: ModuleType) -> None:
    set_sha = tool.plan_copy_back.__globals__["set_last_release_sha"]
    text = '{\n  "bootstrap-sha": "x",\n  "release-type": "python"\n}\n'
    assert set_sha(text, "d" * 40) == (
        '{\n  "bootstrap-sha": "x",\n'
        f'  "last-release-sha": "{"d" * 40}",\n  "release-type": "python"\n}}\n'
    )


def test_copy_back_keeps_what_master_changed_in_pyproject(
    world: World,
    tool: ModuleType,
    commands: list[Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = world.clone / "pyproject.toml"
    text = path.read_text().replace("rs==0.4.0", "rs==0.6.0")
    world.land({"pyproject.toml": text.replace('"rich"', '"rich>=14"')}, "deps")

    assert world.run(tool, "copy-back", "--tag", "v1.1.0", "--execute") == 0

    merged = path.read_text()
    assert 'version = "1.1.0"' in merged
    assert '"rich>=14"' in merged and '"sase-core-rs==0.6.0"' in merged
    assert "master's lines are kept" in capsys.readouterr().out
    assert commands


def test_copy_back_refuses_without_writing(
    world: World,
    tool: ModuleType,
    commands: list[Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = ("copy-back", "--tag", "v1.1.0", "--execute")
    (world.clone / "CHANGELOG.md").write_text("draft\n")
    assert world.run(tool, *run) == 2
    assert "uncommitted changes" in capsys.readouterr().err

    world.land({"CHANGELOG.md": "# Changelog\n\nrewritten\n"}, "docs: rewrite")
    assert world.run(tool, *run) == 2
    assert "same lines in CHANGELOG.md" in capsys.readouterr().err
    assert _status(world) == [] and commands == []


def test_copy_back_runs_once(
    world: World,
    tool: ModuleType,
    commands: list[Any],
    capsys: pytest.CaptureFixture[str],
) -> None:
    run = ("copy-back", "--tag", "v1.1.0", "--execute")
    assert world.run(tool, *run) == 0
    world.land({}, "chore: copy back")
    assert world.run(tool, *run) == 2
    assert "already at 1.1.0" in capsys.readouterr().err
    assert len(commands) == 2


def _publish(world: World) -> None:
    """Make GitHub and PyPI answer like a finished release."""
    digests = {WHEEL: "1" * 64, SDIST: "2" * 64}
    kinds = {WHEEL: "bdist_wheel", SDIST: "sdist"}
    seal = load_candidate_tool().seal_manifest
    world.manifest = seal(
        repository="sase-org/sase",
        version="1.1.0",
        tag=TAG,
        sha=world.release,
        tree="e" * 40,
        generation=1,
        builder_revision="release.yml",
        builder_run_id=200,
        builder_attempt=1,
        core_source_pin="a" * 40,
        core_containment=containment_record(core_version="0.5.0"),
        core_version="0.5.0",
        core_files=[
            {"filename": "sase_core_rs-0.5.0.tar.gz", "sha256": "3" * 64, "size": 1}
        ],
        expected_core_suffixes=[".tar.gz"],
        dists=[
            {
                "filename": name,
                "packagetype": kinds[name],
                "sha256": digest,
                "size": 1,
                "asset": f"gh-release:v1.1.0/{name}",
            }
            for name, digest in digests.items()
        ],
    )
    world.releases = [
        {
            "tag_name": "v1.1.0",
            "draft": False,
            "html_url": "https://github.com/sase-org/sase/releases/tag/v1.1.0",
            "assets": [{"name": "candidate-manifest.json", "id": 7}],
        }
    ]
    world.pypi["https://pypi.org/pypi/sase/1.1.0/json"] = {
        "urls": [
            {
                "filename": name,
                "packagetype": kinds[name],
                "yanked": False,
                "size": 1,
                "digests": {"sha256": digest},
            }
            for name, digest in digests.items()
        ]
    }
    publisher = {"repository": "sase-org/sase", "workflow": "release.yml"}
    for name in digests:
        url = f"https://pypi.org/integrity/sase/1.1.0/{name}/provenance"
        world.pypi[url] = {"attestation_bundles": [{"publisher": publisher}]}
    world.add_run(200, "v1.1.0", world.release, green=CONFIRMED)


def test_proof_writes_five_claims(
    world: World, tool: ModuleType, commands: list[Any], tmp_path: Path
) -> None:
    _publish(world)
    out = tmp_path / "proof.md"
    run = ("proof", "--tag", "v1.1.0", "--out", str(out))
    assert world.run(tool, *run) == 0
    assert not out.exists() and commands == []

    assert world.run(tool, *run, "--execute") == 0
    text = out.read_text()
    assert [line[:5] for line in text.splitlines() if line.startswith("## ")] == [
        f"## {number}." for number in range(1, 6)
    ]
    assert "1" * 64 in text and "actions/runs/200" in text
    assert commands[0][0][:4] == ["uv", "tool", "run", "--refresh"]
    assert world.run(tool, *run, "--execute") == 2


def test_proof_accepts_a_later_resume_run(world: World, tool: ModuleType) -> None:
    _publish(world)
    world.jobs[200][-1]["conclusion"] = "failure"
    world.add_run(201, "v1.1.0", world.release, green=CONFIRMED)
    assert world.run(tool, "proof", "--tag", "v1.1.0") == 0


@pytest.mark.parametrize(
    ("fault", "message"),
    [
        ("draft", "no published release"),
        ("digest", "PUBLISH_CONFLICT"),
        ("yanked", "yanked from PyPI"),
        ("workflow", "was not published by release.yml"),
        ("confirm", "green through confirm"),
    ],
)
def test_proof_refuses_a_false_claim(
    world: World,
    tool: ModuleType,
    commands: list[Any],
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    fault: str,
    message: str,
) -> None:
    _publish(world)
    urls = world.pypi["https://pypi.org/pypi/sase/1.1.0/json"]["urls"]
    if fault == "draft":
        world.releases[0]["draft"] = True
    elif fault == "digest":
        urls[0]["digests"]["sha256"] = "9" * 64
    elif fault == "yanked":
        urls[0]["yanked"] = True
    elif fault == "workflow":
        url = f"https://pypi.org/integrity/sase/1.1.0/{SDIST}/provenance"
        bundle = world.pypi[url]["attestation_bundles"][0]
        bundle["publisher"]["workflow"] = "publish.yml"
    else:
        world.jobs[200][-1]["conclusion"] = "failure"
    out = tmp_path / "proof.md"
    run = ("proof", "--tag", "v1.1.0", "--out", str(out), "--execute")
    assert world.run(tool, *run) == 2
    assert message in capsys.readouterr().err
    assert not out.exists() and commands == []


def test_proof_checks_what_the_public_install_reports(tool: ModuleType) -> None:
    claim = tool.install_claim
    output = '{"packages": [{"name": "sase", "distribution_version": "1.0.0"}]}'
    with pytest.raises(tool.CutRefused, match=r"reports sase 1\.0\.0"):
        claim("1.1.0", output)
