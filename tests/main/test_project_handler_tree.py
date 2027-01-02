"""Tests for ``sase project tree`` and the tree lines in ``sase project show``."""

from __future__ import annotations

import configparser
import json
import re
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from sase import workspace_provider
from sase.bead.attachments.remote_visibility import set_remote_visibility_prober
from sase.config import core
from sase.main.parser import create_parser
from sase.main.project_handler import handle_project_command
from sase.workspace_provider._hookspec import ParsedRepoRef, WorkflowMetadata

_PRIVATE = ("/fleet", "/nut")


def _parse_gh(text: str) -> ParsedRepoRef | None:
    """Parse as the GitHub provider does, including configured hosts."""
    hosts = [*core.load_merged_config().get("github_hosts", []), "github.com"]
    value = text.strip().removeprefix("gh:").removesuffix(".git")
    value = re.sub(r"^git@([^:]+):", r"\1/", value)
    parts = value.split("/")
    if len(parts) == 2:
        parts.insert(0, hosts[0])
    if len(parts) != 3 or parts[0] not in hosts:
        return None
    host, owner, name = parts
    ref = f"{owner}/{name}" if host == hosts[0] else "/".join(parts)
    return ParsedRepoRef(
        workflow_type="gh",
        ref=ref,
        identity_key="/".join(parts).casefold(),
        display=ref,
        name=name,
        web_url=f"https://{host}/{owner}/{name}",
    )


@pytest.fixture
def add_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Callable[..., None]]:
    """Register projects that have a real checkout directory and origin."""
    home = tmp_path / "sase-home"
    monkeypatch.setenv("SASE_HOME", str(home))
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setattr(core, "CONFIG_DIR", tmp_path / "config")
    (tmp_path / "config").mkdir()
    core.clear_config_cache()
    real_parse = workspace_provider.parse_repo_ref
    monkeypatch.setattr(
        workspace_provider,
        "get_all_workflow_metadata",
        lambda: [
            WorkflowMetadata(
                workflow_type=name,
                ref_pattern="",
                display_name=name,
                pre_allocated_env_prefix="",
            )
            for name in ("gh", "git")
        ],
    )
    monkeypatch.setattr(
        workspace_provider,
        "parse_repo_ref",
        lambda kind, text: _parse_gh(text) if kind == "gh" else real_parse(kind, text),
    )
    set_remote_visibility_prober(
        lambda url: (
            "private" if url.removesuffix(".git").endswith(_PRIVATE) else "public"
        )
    )

    def add(
        name: str,
        settings: str = "",
        *,
        key: str = "",
        origin: str = "",
        state: str = "",
    ) -> None:
        workspace = tmp_path / "checkouts" / (key or name)
        (workspace / ".git").mkdir(parents=True)
        (workspace / "sase").mkdir()
        (workspace / "sase" / "sase.yml").write_text(settings, encoding="utf-8")
        parser = configparser.ConfigParser()
        url = origin or f"git@github.com:org/{name}.git"
        parser['remote "origin"'] = {"url": url}
        with (workspace / ".git" / "config").open("w", encoding="utf-8") as handle:
            parser.write(handle)
        key = key or f"gh_org__{name}"
        directory = home / "projects" / key
        directory.mkdir(parents=True)
        (directory / f"{key}.sase").write_text(
            f"{f'PROJECT_STATE: {state}' + chr(10) if state else ''}"
            f"PROJECT_NAME: {name}\nWORKSPACE_DIR: {workspace}\n",
            encoding="utf-8",
        )

    yield add
    set_remote_visibility_prober(None)
    core.clear_config_cache()


def _run(capsys: pytest.CaptureFixture[str], *argv: str, code: int = 0) -> str:
    args = create_parser(only="project").parse_args(["project", *argv])
    with pytest.raises(SystemExit) as exc:
        handle_project_command(args)
    captured = capsys.readouterr()
    assert exc.value.code == code, captured.err
    return captured.err if code else captured.out


def _nodes(capsys: pytest.CaptureFixture[str], *argv: str) -> dict[str, Any]:
    document = json.loads(_run(capsys, "tree", *argv, "--json"))
    return {node["name"]: node for node in document["nodes"]}


def _add_family(add: Callable[..., None]) -> None:
    add(
        "dev",
        "repo_type: area\nparent: gh:org/life\nsummary: Software projects\n",
        key="gh_old-owner__dev",
    )
    add(
        "bob-cli",
        "repo_type: project\nparent: gh:org/dev\nsummary: Command line for a vault\n"
        "repos:\n  linked:\n"
        "    - {name: bob-plugins, path: ../p, relation: child}\n"
        "    - {name: nut, path: ../n, relation: child, repo: gh:org/nut}\n"
        "    - {name: beside, path: ../b}\n",
    )
    add("fleet", "repo_type: area\nparent: gh:org/dev\n")
    add("sase", "is_sase_managed: true\nparent: gh:org/dev\nsummary: Runs agents\n")
    add("sase-bob")


def test_tree_draws_the_family(
    add_project: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    _add_family(add_project)

    assert _run(capsys, "tree") == (
        "life              area · not on this machine\n"
        "└── +dev          area · Software projects\n"
        "    ├── +bob-cli  Command line for a vault\n"
        "    │   └── bob-plugins, nut (private)\n"
        "    ├── +fleet    area · private\n"
        "    └── +sase     Runs agents\n"
        "\n"
        "No parent: +sase-bob\n"
    )


def test_tree_of_one_project_keeps_its_lineage_and_what_is_below(
    add_project: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    _add_family(add_project)

    expected = (
        "life          area · not on this machine\n"
        "└── +dev      area · Software projects\n"
        "    └── +sase  Runs agents\n"
    )
    out = _run(capsys, "tree", "+sase")
    assert [line.split() for line in out.splitlines()] == [
        line.split() for line in expected.splitlines()
    ]
    assert list(_nodes(capsys, "dev")) == ["life", "dev", "bob-cli", "fleet", "sase"]
    assert list(_nodes(capsys, "life")) == list(_nodes(capsys, "gh:org/life"))
    assert _run(capsys, "tree", "sase-bob") == "+sase-bob\n\nNo parent: +sase-bob\n"
    assert "'nope' is not in the project tree" in _run(capsys, "tree", "nope", code=1)


def test_tree_json_has_the_same_facts(
    add_project: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    _add_family(add_project)
    nodes = _nodes(capsys)

    # The directory key names an old owner; the origin decides the address.
    assert nodes["sase"]["parent"] == nodes["dev"]["id"] == "gh_old-owner__dev"
    assert nodes["dev"]["repo"]["address"] == "gh:org/dev"
    assert nodes["sase"]["repo_type"] == "project"
    assert nodes["sase-bob"]["repo_type"] is None
    assert nodes["fleet"]["repo"]["visibility"] == "private"
    assert nodes["sase"]["tag"] == "+sase" and nodes["sase"]["accent"]
    assert nodes["life"]["tag"] is None and nodes["life"]["on_machine"] is False


def test_tree_puts_problems_last_with_a_fix(
    add_project: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    add_project("a", "repo_type: area\nparent: gh:org/b\n")
    add_project("b", "repo_type: area\nparent: gh:org/a\n")
    add_project("bad", "repo_type: project\nparent: 'gh:one/two/three/four'\n")
    add_project("odd", "repo_type: thing\n")

    out = _run(capsys, "tree")
    problems = out.split("Problems:\n")[1].splitlines()

    assert problems[0].startswith("  ✗ bad: parent: not recognized")
    assert problems[1] == "    Fix: Correct sase/sase.yml in bad."
    assert problems[2].startswith("  ✗ odd: repo_type must be area or project")
    assert problems[4] == "  ✗ These parents form a loop: a → b → a."
    assert problems[5].startswith("    Fix: Change or remove `parent`")
    assert "No parent:" not in out
    assert "Parent: - (its parents form a loop" in _run(capsys, "show", "a")


def test_disabled_projects_appear_only_inside_the_tree(
    add_project: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    add_project("dev", "repo_type: project\n", state="disabled")
    add_project("old", state="disabled")
    add_project("sase", "repo_type: project\nparent: gh:org/dev\n")

    out = _run(capsys, "tree")
    assert out.splitlines()[0].split() == ["+dev", "disabled"]
    assert "+old" not in out


def test_git_and_enterprise_parents_match(
    add_project: Callable[..., None],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "config" / "sase.yml").write_text(
        "github_hosts: [github.com, ghe.example.com]\n", encoding="utf-8"
    )
    core.clear_config_cache()
    bare = tmp_path / "sase-home" / "repos" / "tools.git"
    add_project("tools", "repo_type: area\n", key="tools", origin=str(bare))
    add_project("one", "repo_type: project\nparent: git:tools\n")
    add_project(
        "corp",
        "repo_type: area\n",
        key="gh_corp__corp",
        origin="git@ghe.example.com:team/corp.git",
    )
    add_project("two", "repo_type: project\nparent: gh:ghe.example.com/team/corp\n")
    add_project("three", "repo_type: project\nparent: gh:team/corp\n")

    nodes = _nodes(capsys)
    assert nodes["one"]["parent"] == "tools"
    assert nodes["two"]["parent"] == "gh_corp__corp"
    # The same owner and name on github.com is a different repo.
    assert nodes["three"]["parent"] == "github.com/team/corp"


def test_show_names_the_type_parent_and_lineage_without_the_network(
    add_project: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    _add_family(add_project)

    def refuse(url: str) -> str:
        pytest.fail(f"probed {url}")

    set_remote_visibility_prober(refuse)

    lines = _run(capsys, "show", "sase").splitlines()
    assert "Type: project" in lines
    assert "Parent: dev (gh:org/dev)" in lines
    assert "Lineage: life › dev › sase" in lines
    dev = _run(capsys, "show", "dev").splitlines()
    assert "Parent: life (gh:org/life), not on this machine" in dev
    alone = _run(capsys, "show", "sase-bob").splitlines()
    assert {"Type: -", "Parent: -", "Lineage: -"} <= set(alone)

    payload = json.loads(_run(capsys, "show", "sase", "--json"))
    assert payload["repo_type"] == "project"
    assert payload["lineage"] == ["life", "dev", "sase"]
    assert payload["parent"] == {
        "name": "dev",
        "address": "gh:org/dev",
        "on_machine": True,
    }


def test_show_survives_an_unreadable_tree(
    add_project: Callable[..., None],
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    add_project("sase")
    (tmp_path / "config" / "sase.yml").write_text("projects: [\n", encoding="utf-8")
    core.clear_config_cache()

    out = _run(capsys, "show", "sase")
    assert "Project: sase" in out
    assert "Lineage:" not in out
    assert "Could not read the project tree" in _run(capsys, "tree", code=1)


def test_an_empty_machine_says_so(
    add_project: Callable[..., None], capsys: pytest.CaptureFixture[str]
) -> None:
    del add_project
    assert "No projects." in _run(capsys, "tree")
