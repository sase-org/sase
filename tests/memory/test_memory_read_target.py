"""Tests for the project and checkout ``sase memory read/show -p`` means."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
from pathlib import Path
import re
import shlex

import pytest

from sase._observed_repo_markers import ObservedRepoRecord, record_observed_repo
from sase.agent.launch_project import resolve_launch_project_key
from sase.config import core as config_core
from sase.linked_repos import record_opened_external_repo, record_opened_linked_repo
from sase.main.parser import create_parser
from sase.memory.cli_read import handle_memory_read_command
from sase.memory.cli_show import handle_memory_show_command
from sase.memory.read_log import read_memory_read_events
from sase.memory.read_target import resolve_memory_read_target
from sase.memory.selector_models import MemorySelectorError

_COMMAND = re.compile(r"\(cd [^)]*\)|sase memory (?:read|show) [^`)\n]*")


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _note(root: Path, name: str, body: str, *, kind: str = "reference") -> None:
    parent = "" if kind == "core" else "parent: AGENTS.md\n"
    _write(
        root / "sase" / "memory" / name,
        f"---\ntype: {kind}\n{parent}description: About {name}.\n---\n{body}\n",
    )


def _web(root: Path, slug: str, strands: dict[str, str], *, loading: str) -> None:
    _write(
        root / "sase" / "memory" / f"{slug}.md",
        "---\ntype: core\nweb: true\nroster: list\nroster_label: RECORDS\n"
        f"strand_noun: record\ndescription: The {slug}.\nroster_loading: {loading}\n"
        "---\n\nPreamble.\n",
    )
    for strand, body in strands.items():
        _write(
            root / "sase" / "memory" / slug / f"{strand}.md",
            f"---\nkeyword: {strand}\nsummary: About {strand}.\n---\n{body}\n",
        )


@dataclass(frozen=True)
class _Layout:
    root: Path
    home: Path
    artifacts: Path
    dev: Path
    dev_run: Path
    bob: Path
    capsys: pytest.CaptureFixture[str]
    monkeypatch: pytest.MonkeyPatch

    def project(self, key: str, name: str, aliases: str = "") -> Path:
        checkout = self.root / "primary" / name
        checkout.mkdir(parents=True, exist_ok=True)
        extra = f"PROJECT_ALIASES: {aliases}\n" if aliases else ""
        _write(
            self.root / "sase-home" / "projects" / key / f"{key}.sase",
            f"WORKSPACE_DIR: {checkout}\nPROJECT_NAME: {name}\n{extra}",
        )
        return checkout

    def open_external(self, name: str, checkout: Path) -> None:
        checkout.mkdir(parents=True, exist_ok=True)
        record_opened_external_repo(name, str(checkout), reason="work")

    def observe(self, name: str, checkout: Path) -> None:
        checkout.mkdir(parents=True, exist_ok=True)
        record_observed_repo(
            self.artifacts,
            ObservedRepoRecord(
                name=name,
                kind="external",
                workspace_dir=str(checkout),
                workspace_num=9,
                run_workspace_num=3,
                ref=name,
            ),
        )

    def run(self, *argv: str) -> tuple[str, str]:
        """Run one parsed ``sase memory`` command; return ``(stdout, stderr)``."""
        args = create_parser().parse_args(["memory", *argv])
        handler: Callable[..., None] = (
            handle_memory_read_command
            if argv[0] == "read"
            else handle_memory_show_command
        )
        self.capsys.readouterr()
        try:
            handler(args)
        except SystemExit:
            pass
        captured = self.capsys.readouterr()
        return captured.out, captured.err

    def paste(self, command: str) -> tuple[str, str]:
        """Run a printed command from the agent's checkout, as a shell would."""
        match = re.fullmatch(r"\(cd (.+?) && (.+)\)", command)
        directory = self.dev_run
        if match is not None:
            (path,) = shlex.split(match[1])
            directory, command = Path(path), match[2]
        words = shlex.split(command)
        assert words[:2] == ["sase", "memory"]
        with self.monkeypatch.context() as patch:
            patch.chdir(directory)
            return self.run(*words[2:])


@pytest.fixture
def layout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> _Layout:
    """A ``dev`` agent in its own checkout, beside a registered ``bob-cli``."""
    home = tmp_path / "home"
    home.mkdir()
    artifacts = tmp_path / "sase-home/projects/gh_me__dev/artifacts/ace-run/1"
    artifacts.mkdir(parents=True)
    dev_run = tmp_path / "workspaces" / "dev_3"
    dev_run.mkdir(parents=True)
    result = _Layout(
        root=tmp_path,
        home=home,
        artifacts=artifacts,
        dev=tmp_path / "primary/dev",
        dev_run=dev_run,
        bob=tmp_path / "primary/bob-cli",
        capsys=capsys,
        monkeypatch=monkeypatch,
    )
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("SASE_AGENT_NAME", "agent-a")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    monkeypatch.setenv("SASE_ACTIVE_PROJECT_DIR", str(dev_run))
    monkeypatch.delenv("SASE_AGENT_PROJECT_FILE", raising=False)
    monkeypatch.delenv("SASE_LINKED_REPOS_JSON", raising=False)
    monkeypatch.delenv("SASE_SIBLING_REPOS_JSON", raising=False)
    monkeypatch.chdir(dev_run)

    result.project("gh_me__dev", "dev")
    result.project("gh_me__bob-cli", "bob-cli", aliases="bob")
    _note(result.dev, "rules.md", "registered dev rules")
    _note(dev_run, "rules.md", "running dev rules")
    _note(dev_run, "own_core.md", "own core", kind="core")
    _note(result.bob, "docs.md", "registered bob docs")
    _note(home, "vault.md", "home vault")
    return result


# --- the reader -------------------------------------------------------------


def test_reader_is_the_launch_project_wherever_the_agent_stands(
    layout: _Layout, monkeypatch: pytest.MonkeyPatch
) -> None:
    for directory in (layout.dev_run, layout.bob, layout.home):
        assert resolve_launch_project_key(directory) == "gh_me__dev"

    monkeypatch.delenv("SASE_ARTIFACTS_DIR")
    spec = layout.root / "sase-home/projects/gh_me__bob-cli/gh_me__bob-cli.sase"
    monkeypatch.setenv("SASE_AGENT_PROJECT_FILE", str(spec))
    assert resolve_launch_project_key(layout.dev) == "gh_me__bob-cli"

    monkeypatch.delenv("SASE_AGENT_PROJECT_FILE")
    assert resolve_launch_project_key(layout.dev) == "gh_me__dev"


# --- what -p accepts --------------------------------------------------------


@pytest.mark.parametrize("ref", ["dev", "+dev", "gh_me__dev"])
def test_own_project_reads_the_running_checkout(layout: _Layout, ref: str) -> None:
    out, _ = layout.run("show", "-p", ref, "rules.md")
    assert out == layout.run("show", "rules.md")[0] == "running dev rules\n"

    _, err = layout.run("show", "-p", ref, "own_core.md")
    assert "always-loaded context" in err


@pytest.mark.parametrize("ref", ["bob-cli", "+bob-cli", "bob", "gh_me__bob-cli"])
def test_registered_checkout_answers_until_the_run_opens_one(
    layout: _Layout, ref: str
) -> None:
    out, _ = layout.run("show", "-p", ref, "docs.md")
    assert out == (
        f"Memory of +bob-cli, read from its registered checkout: {layout.bob}\n"
        "\nregistered bob docs\n"
    )

    opened = layout.dev_run / "sase/repos/external/projects/bob-cli"
    _note(opened, "docs.md", "opened bob docs")
    layout.open_external("bob-cli", opened)
    out, _ = layout.run("show", "-p", ref, "docs.md")
    assert out == (
        f"Memory of +bob-cli, read from the checkout you opened: {opened}\n"
        "\nopened bob docs\n"
    )
    target = resolve_memory_read_target(ref)
    assert target is not None
    assert (target.key, target.kind, target.opened) == (
        "gh_me__bob-cli",
        "project",
        True,
    )


def test_a_removed_opened_checkout_falls_back_to_the_registered_one(
    layout: _Layout,
) -> None:
    gone = layout.root / "gone"
    layout.open_external("bob-cli", gone)
    gone.rmdir()

    assert "registered bob docs" in layout.run("show", "-p", "bob-cli", "docs.md")[0]


def test_observed_checkouts_count_only_without_an_owned_one(layout: _Layout) -> None:
    first, second, owned = (layout.root / name for name in ("w8", "w9", "owned"))
    for checkout in (first, second, owned):
        _note(checkout, "docs.md", f"docs in {checkout.name}")
    layout.observe("bob-cli", first)
    assert "docs in w8" in layout.run("show", "-p", "bob-cli", "docs.md")[0]

    layout.observe("bob-cli", second)
    out, err = layout.run("show", "-p", "bob-cli", "docs.md")
    assert out == ""
    assert str(first) in err and str(second) in err

    layout.open_external("bob-cli", owned)
    assert "docs in owned" in layout.run("show", "-p", "bob-cli", "docs.md")[0]


def _configure_linked(layout: _Layout, name: str, primary: Path) -> None:
    layout.monkeypatch.setenv(
        "SASE_LINKED_REPOS_JSON",
        json.dumps([{"name": name, "kind": "linked", "primary_dir": str(primary)}]),
    )


def test_unopened_linked_repo_names_the_open_command(layout: _Layout) -> None:
    _configure_linked(layout, "core", layout.root / "primary/core")

    _, err = layout.run("show", "-p", "+core", "docs.md")
    assert '`sase repo open core -r "<why>"`' in err

    layout.monkeypatch.chdir(layout.home)
    _, err = layout.run("show", "-p", "core", "docs.md")
    assert f'`(cd {layout.dev_run} && sase repo open core -r "<why>")`' in err


def test_unregistered_repo_can_be_read_and_records_under_reader(
    layout: _Layout,
) -> None:
    clone = layout.dev_run / "sase/repos/linked/core"
    _note(clone, "docs.md", "core docs")
    _configure_linked(layout, "core", layout.root / "primary/core")
    record_opened_linked_repo("core", str(clone), reason="work")

    show_out, _ = layout.run("show", "-p", "core", "docs.md")
    assert show_out.startswith("Memory of core (linked repo), read from the checkout")

    read_out, err = layout.run("read", "-p", "core", "docs.md", "-r", "why")
    assert err == ""
    assert read_out == show_out
    (event,) = read_memory_read_events(project="gh_me__dev")
    assert event.project == "dev"
    assert event.canonical_path == "docs.md"
    assert event.target_project == "core"
    assert event.target_kind == "linked"
    assert event.target_root == str(clone.resolve())
    assert event.scope_origin == (("docs.md", "project"),)
    assert not (layout.root / "sase-home/projects/core").exists()


def test_linked_repo_is_a_project_by_checkout_not_by_name(layout: _Layout) -> None:
    clone = layout.dev_run / "sase/repos/linked/tools"
    clone.mkdir(parents=True)
    record_opened_linked_repo("tools", str(clone), reason="work")
    layout.project("gh_me__tools", "tools")

    # The unrelated project of the same name does not lend the clone its identity.
    target = resolve_memory_read_target("tools")
    assert target is not None and (target.key, target.kind) == ("tools", "linked")

    _configure_linked(layout, "tools", layout.root / "primary/tools")
    target = resolve_memory_read_target("tools")
    assert target is not None and target.key == "gh_me__tools"


@pytest.mark.parametrize("ref", ["nope", "+", "home"])
def test_unknown_project_is_refused(layout: _Layout, ref: str) -> None:
    with pytest.raises(MemorySelectorError):
        resolve_memory_read_target(ref)


@pytest.mark.parametrize("ref", ["fleet", "+NET"])
def test_project_not_set_up_here_names_its_setup_command(
    layout: _Layout, ref: str
) -> None:
    _write(
        Path(config_core.CONFIG_DIR) / "sase.yml",
        "projects: {fleet: {repo: git:tools, aliases: [net]}}\n",
    )
    config_core.clear_config_cache()
    with pytest.raises(MemorySelectorError, match="`sase project add fleet`"):
        resolve_memory_read_target(ref)


# --- what -p prints ---------------------------------------------------------


def test_foreign_core_note_can_be_read_and_is_audited(layout: _Layout) -> None:
    _note(layout.bob, "gotchas.md", "bob gotchas", kind="core")

    out, _ = layout.run("read", "-p", "bob-cli", "gotchas.md", "-r", "why")

    assert out.endswith("\nbob gotchas\n")
    assert read_memory_read_events(project="bob-cli") == ()
    (event,) = read_memory_read_events(project="gh_me__dev")
    assert event.project == "dev"
    assert event.canonical_path == "gotchas.md"
    assert event.target_project == "gh_me__bob-cli"
    assert event.target_kind == "project"
    assert event.target_root == str(layout.bob.resolve())
    assert event.scope_origin == (("gotchas.md", "project"),)


def _assert_commands_work(layout: _Layout, text: str, expected: dict[str, str]) -> None:
    """Paste every command in *text*; each must print its expected body."""
    commands = [
        command.replace("<keyword>", "alpha") for command in _COMMAND.findall(text)
    ]
    assert len(commands) == len(expected), commands
    for command in commands:
        selector = next(key for key in expected if f" {key}" in command)
        out, err = layout.paste(command)
        assert expected[selector] in out, (command, out, err)


def test_home_selectors_are_refused_with_commands_that_work(layout: _Layout) -> None:
    _web(layout.home, "tips", {"alpha": "home alpha"}, loading="always")
    _note(layout.home, "always.md", "home core", kind="core")

    out, err = layout.run("show", "-p", "bob-cli", "vault.md", "tips:alpha", "tips")
    assert out == ""
    assert "vault.md is a home note" in err
    assert " -p " not in err
    _assert_commands_work(
        layout,
        err,
        {
            "vault.md": "home vault",
            "tips:alpha": "home alpha",
            "roster:tips": "About alpha.",
        },
    )

    _, err = layout.run("show", "-p", "bob-cli", "always.md")
    assert "home core note" in err and not _COMMAND.findall(err)


def test_home_command_leaves_a_checkout_that_hides_the_note(layout: _Layout) -> None:
    _note(layout.dev_run, "vault.md", "dev's own vault")

    _, err = layout.run("show", "-p", "bob-cli", "vault.md")

    _assert_commands_work(layout, err, {"vault.md": "home vault"})


def _seed_linked_notes(root: Path) -> dict[str, str]:
    """Seed a hub whose sections print one command per expected selector."""
    _web(root, "facts", {"alpha": "alpha body"}, loading="on_demand")
    _note(root, "gotchas.md", "bob gotchas", kind="core")
    _note(
        root,
        "hub.md",
        "[[gotchas.md]] [[facts:alpha]] [[facts.md]] [[vault.md]] ![[vault.md]]",
    )
    _write(
        root / "sase/memory/leaf.md",
        "---\ntype: reference\nparent: sase/memory/hub.md\ndescription: Leaf.\n"
        "---\nleaf body\n",
    )
    return {
        "leaf.md": "leaf body",
        "gotchas.md": "bob gotchas",
        "facts:alpha": "alpha body",
        "roster:facts": "About alpha.",
        "vault.md": "home vault",
    }


def test_note_sections_print_commands_that_work(layout: _Layout) -> None:
    expected = _seed_linked_notes(layout.bob)

    out, _ = layout.run("show", "-p", "bob-cli", "hub.md")

    assert "already in your context" not in out
    # Home memory is listed, never expanded as if it were bob-cli's.
    assert "home vault" not in out
    assert "`sase memory read vault.md -r" in out
    _assert_commands_work(layout, out, expected)

    payload = json.loads(layout.run("show", "-p", "bob-cli", "hub.md", "-f", "json")[0])
    assert payload["target"]["name"] == "bob-cli"
    entries = [*payload["children"], *payload["linked_references"]]
    text = "\n".join(entry["command"] for entry in entries)
    _assert_commands_work(layout, text, expected)


@pytest.mark.parametrize("verb", ["read", "show"])
def test_web_hints_print_commands_that_work(layout: _Layout, verb: str) -> None:
    _web(layout.bob, "facts", {"alpha": "alpha body"}, loading="on_demand")
    reason = ("-r", "why") if verb == "read" else ()
    expected = {"facts:alpha": "alpha body", "roster:facts": "About alpha."}

    _, err = layout.run(verb, "-p", "bob-cli", "facts", *reason)
    assert err.count(f"sase memory {verb} -p bob-cli ") == 2
    _assert_commands_work(layout, err, expected)

    _, err = layout.run(verb, "-p", "bob-cli", "facts.md", *reason)
    assert "always-loaded" not in err
    _assert_commands_work(layout, err, expected)

    out, _ = layout.run(verb, "-p", "bob-cli", "roster:facts", *reason)
    _assert_commands_work(layout, out, {"facts:alpha": "alpha body"})


def test_running_inside_another_checkout_keeps_working(layout: _Layout) -> None:
    """The ``(cd <path> && …)`` form still reads and still falls back to home."""
    expected = _seed_linked_notes(layout.bob)
    layout.monkeypatch.chdir(layout.bob)

    out, _ = layout.run("read", "hub.md", "-r", "why")
    assert out.startswith("Memory of +bob-cli, read from the current directory: ")
    assert "sase memory read -p bob-cli leaf.md" in out
    _assert_commands_work(layout, out, expected)
    assert "home vault" in layout.run("read", "vault.md", "-r", "why")[0]


def test_a_checkout_no_name_reaches_prints_the_cd_form(layout: _Layout) -> None:
    for name in ("w 8", "w 9"):
        _seed_linked_notes(layout.root / name)
        layout.observe("bob-cli", layout.root / name)
    layout.monkeypatch.chdir(layout.root / "w 8")

    out, _ = layout.run("show", "hub.md")

    assert f"(cd '{layout.root / 'w 8'}' && sase memory read leaf.md" in out


def test_own_output_is_unchanged(layout: _Layout) -> None:
    _seed_linked_notes(layout.dev_run)

    out, _ = layout.run("show", "hub.md")

    assert "Memory of" not in out
    assert "already in your context" in out
    assert not _COMMAND.findall(out)


def test_a_person_outside_any_run_works_for_the_current_directory(
    layout: _Layout,
) -> None:
    for key in ("SASE_ARTIFACTS_DIR", "SASE_ACTIVE_PROJECT_DIR", "SASE_AGENT_NAME"):
        layout.monkeypatch.delenv(key)
    layout.monkeypatch.chdir(layout.bob)

    assert layout.run("show", "-p", "bob-cli", "docs.md")[0] == "registered bob docs\n"
    assert layout.run("show", "docs.md")[0] == "registered bob docs\n"
    out, _ = layout.run("show", "-p", "dev", "rules.md")
    assert out.startswith("Memory of +dev, read from its registered checkout: ")
