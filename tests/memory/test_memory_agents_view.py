"""Tests for the audited, trimmed ``AGENTS.md`` project-rules view."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
import re
import shlex

import pytest
from rich.console import Console
from rich.text import Text

from sase.ace.tui import memory_reads as memory_reads_module
from sase.ace.tui.memory_reads import load_memory_reads_for_agent_context
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets.prompt_panel._agent_context import (
    append_agent_context_section,
)
from sase.linked_repos import record_opened_external_repo, record_opened_linked_repo
from sase.main.parser import create_parser
from sase.memory.agents_view import _qualify_text
from sase.memory.blob_oid import git_blob_oid
from sase.memory.cli_read import handle_memory_read_command
from sase.memory.cli_show import handle_memory_show_command
from sase.memory.commands import MemoryCommands
from sase.memory.history.cli_history_selectors import translate_history_selector
from sase.memory.memory_read_report import (
    MemoryReadReportSpec,
    _build_memory_read_report,
    memory_read_file_paths,
)
from sase.memory.read_log import (
    memory_read_log_path,
    read_memory_read_events,
)
from sase.memory.target_reads import (
    memory_read_target_for_project,
    query_memory_target_reads,
)
from sase.project_tags.catalog import ProjectTagCatalog, ProjectTagTarget

# Authored commands may wrap onto the next line inside their backticks.
_COMMAND = re.compile(r"\(cd [^)]*\)|sase\s+memory\s+(?:read|show)\s[^`)]*")


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _note(
    root: Path,
    name: str,
    body: str,
    *,
    kind: str = "reference",
    parent: str = "AGENTS.md",
    description: str | None = None,
    priority: int | None = None,
) -> Path:
    lines = ["---", f"type: {kind}"]
    if kind == "reference":
        lines.append(f"parent: {parent}")
    if description is not None:
        lines.append(f"description: {description}")
    elif kind == "reference":
        lines.append(f"description: Read when changing {name}.")
    if priority is not None:
        lines.append(f"priority: {priority}")
    lines.append("---")
    path = root / "sase" / "memory" / name
    _write(path, "\n".join(lines) + f"\n{body.rstrip()}\n")
    return path


def _web(
    root: Path,
    slug: str,
    strands: dict[str, tuple[str, str]],
    *,
    loading: str = "always",
    roster: str = "list",
    title: str | None = None,
    read_when: tuple[str, ...] = (),
    on_disk_roster: str = "",
    preamble: str = "",
) -> Path:
    header_lines = [
        "---",
        "web: true",
        f"roster: {roster}",
        f"roster_label: {slug.upper()}",
        "strand_noun: record",
        f"description: The {slug} web.",
    ]
    if loading == "on_demand":
        header_lines.append("roster_loading: on_demand")
    if read_when:
        header_lines.append("roster_read_when:")
        header_lines.extend(f"  - {item}" for item in read_when)
    header_lines.append("---")
    heading = f"# {title or slug.capitalize()}"
    body = f"{heading}\n\nPreamble for {slug}.\n"
    if preamble:
        body += f"\n{preamble}\n"
    if on_disk_roster:
        body += (
            f"\n<!-- sase:strands -->\n\n{on_disk_roster}\n\n<!-- /sase:strands -->\n"
        )
    descriptor = root / "sase" / "memory" / f"{slug}.md"
    _write(descriptor, "\n".join(header_lines) + "\n" + body)
    for strand_slug, (summary, strand_body) in strands.items():
        _write(
            root / "sase" / "memory" / slug / f"{strand_slug}.md",
            f"---\nkeyword: {strand_slug}\nsummary: {summary}\n---\n{strand_body}\n",
        )
    return descriptor


@dataclass(frozen=True)
class _Fixture:
    root: Path
    home: Path
    sase_home: Path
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
            self.sase_home / "projects" / key / f"{key}.sase",
            f"WORKSPACE_DIR: {checkout}\nPROJECT_NAME: {name}\n{extra}",
        )
        return checkout

    def run(self, *argv: str, console: Console | None = None) -> tuple[int, str, str]:
        args = create_parser().parse_args(["memory", *argv])
        handler: Callable[..., None] = (
            handle_memory_read_command
            if argv[0] == "read"
            else handle_memory_show_command
        )
        self.capsys.readouterr()
        code = 0
        try:
            handler(args, console=console)
        except SystemExit as exc:
            code = int(exc.code or 0)
        captured = self.capsys.readouterr()
        return code, captured.out, captured.err

    def paste(self, command: str) -> tuple[int, str, str]:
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


def _seed_full_project(root: Path, *, marker: str = "registered") -> dict[str, Path]:
    """Seed a full SASE project with authored + generated notes, webs, repos, and task types."""
    paths: dict[str, Path] = {}
    paths["agents"] = root / "AGENTS.md"
    _write(paths["agents"], f"# Bob CLI ({marker})\n\nFull rendered AGENTS.md.\n")
    _write(
        root / "sase" / "sase.yml",
        "is_sase_managed: true\n"
        "repos:\n"
        "  linked:\n"
        "    - name: bob-core\n"
        "      path: ../bob-core\n"
        "      description: Auto-cloned core crate.\n"
        "      auto_clone: true\n"
        "    - name: bob-plugins\n"
        "      path: ../bob-plugins\n"
        f"      description: Obsidian plugins for bob ({marker}). "
        "Run `sase memory show docs.md`.\n"
        "  sidecar:\n"
        "    custom:\n"
        "      research:\n"
        "        description: Durable bob research reports.\n"
        "bead:\n"
        "  task_types:\n"
        "    - schema_version: 1\n"
        "      task_type: release\n"
        "      label: Release\n"
        f"      summary: Cut and verify a {marker} release branch.\n"
        "      when_to_use: File when preparing a release.\n"
        "      glyph: R\n"
        "      fields: []\n"
        "      body_template: '## Release'\n"
        "    - schema_version: 1\n"
        "      task_type: internal\n"
        "      label: Internal\n"
        "      summary: Non-agent-creatable internal type.\n"
        "      when_to_use: Never by agents.\n"
        "      agent_creatable: false\n"
        "      glyph: I\n"
        "      fields: []\n"
        "      body_template: '## Internal'\n",
    )
    _write(
        root / "sase" / "task_types.json",
        json.dumps(
            {
                "types": [
                    {
                        "task_type": "bug",
                        "label": "Bug",
                        "summary": "Builtin bug type.",
                        "when_to_use": "Builtin bug.",
                        "agent_creatable": True,
                        "source": "builtin",
                    },
                    {
                        "task_type": "vault_sync",
                        "label": "Vault sync",
                        "summary": "Sync the Obsidian vault safely.",
                        "when_to_use": (
                            "Use for vault sync failures. "
                            "See `sase memory show decisions:beta`."
                        ),
                        "agent_creatable": True,
                        "source": "plugin",
                    },
                ]
            }
        ),
    )

    # Generated SASE notes (all omitted by origin).
    _note(
        root,
        "sase.md",
        "# SASE\n\nShared generated SASE rules.",
        kind="core",
        priority=10,
    )
    _note(root, "sase_artifacts.md", "# Artifacts\n\nGenerated artifact docs.")
    _note(root, "sase_beads.md", "# Beads\n\nGenerated bead docs.")
    _note(
        root,
        "sase_sizes.md",
        "# Sizes\n\nGenerated size docs.",
        parent="sase/memory/sase_beads.md",
    )
    _web(
        root,
        "task_types",
        {
            "bug": ("Builtin bug summary.", "Builtin bug strand body."),
            "release": ("Release summary.", f"Release strand body ({marker})."),
        },
        loading="always",
        title="Task Bead Types",
    )

    # Authored core notes (priority 15 before priority 20).
    paths["arch"] = _note(
        root,
        "architecture.md",
        f"# Architecture\n\nBob architecture ({marker}).\n\n"
        'Read `sase memory read docs.md -r "<why>"` before changing it.',
        kind="core",
        priority=15,
    )
    paths["gotchas"] = _note(
        root,
        "gotchas.md",
        f"# Gotchas\n\nNever edit Cargo.toml versions ({marker}).\n\n"
        'Read `sase memory read -p bob-cli cli_rules.md -r "<why>"` for flags\n'
        'and `sase memory read vault.md -r "<why>"` for the vault.',
        kind="core",
        priority=20,
    )

    # Authored reference notes (two top-level + one nested child).
    _note(
        root,
        "cli_rules.md",
        f"# CLI Rules\n\nBob CLI rules ({marker}).",
        description="Read when adding bob CLI flags.",
    )
    _note(
        root,
        "docs.md",
        f"# Docs\n\nBob docs rules ({marker}).",
        description=(
            "Read before changing bob docs. Terms are in "
            "`sase memory show glossary:capture`."
        ),
    )
    _note(
        root,
        "docs_child.md",
        "# Docs Child\n\nNested child body.",
        parent="sase/memory/docs.md",
        description="Nested child under docs.md.",
    )

    # Authored webs: one on-demand (with stale full roster on disk!) and one always-loaded.
    paths["decisions"] = _web(
        root,
        "decisions",
        {
            "alpha": ("Alpha decision summary.", f"Alpha body ({marker})."),
            "beta": ("Beta decision summary.", f"Beta body ({marker})."),
        },
        loading="on_demand",
        title="Decisions",
        read_when=("before writing a plan",),
        on_disk_roster="1. **Alpha** (`alpha`) - ON_DISK_ROSTER_SHOULD_NOT_PRINT",
        preamble=(
            "Before planning, run `sase memory read\n"
            'roster:decisions -r "<why>"` and cite what governs.'
        ),
    )
    paths["glossary"] = _web(
        root,
        "glossary",
        {
            "capture": ("Capture term summary.", f"Capture body ({marker})."),
        },
        loading="always",
        roster="inline",
        title="Glossary Terms",
    )
    return paths


@pytest.fixture
def env(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> _Fixture:
    home = tmp_path / "home"
    home.mkdir()
    sase_home = tmp_path / "sase-home"
    artifacts = sase_home / "projects" / "gh_me__dev" / "artifacts" / "ace-run" / "1"
    artifacts.mkdir(parents=True)
    dev_run = tmp_path / "workspaces" / "dev_3"
    dev_run.mkdir(parents=True)
    fixture = _Fixture(
        root=tmp_path,
        home=home,
        sase_home=sase_home,
        artifacts=artifacts,
        dev=tmp_path / "primary" / "dev",
        dev_run=dev_run,
        bob=tmp_path / "primary" / "bob-cli",
        capsys=capsys,
        monkeypatch=monkeypatch,
    )
    monkeypatch.setenv("SASE_HOME", str(sase_home))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("SASE_AGENT_NAME", "agent-a")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    monkeypatch.setenv("SASE_ACTIVE_PROJECT_DIR", str(dev_run))
    monkeypatch.delenv("SASE_AGENT_PROJECT_FILE", raising=False)
    monkeypatch.delenv("SASE_LINKED_REPOS_JSON", raising=False)
    monkeypatch.delenv("SASE_SIBLING_REPOS_JSON", raising=False)
    monkeypatch.chdir(dev_run)
    memory_reads_module._memory_reads_cache.clear()
    memory_reads_module._memory_reads_context_cache.clear()

    fixture.project("gh_me__dev", "dev")
    fixture.project("gh_me__bob-cli", "bob-cli", aliases="bob")

    # Seed reader's own checkout and home with distinct memory and a custom task type
    # to verify nothing leaks from cwd or home into another project's view.
    _write(
        dev_run / "sase" / "sase.yml",
        "bead:\n"
        "  task_types:\n"
        "    - schema_version: 1\n"
        "      task_type: dev_only\n"
        "      label: Dev Only\n"
        "      summary: Only exists in dev.\n"
        "      when_to_use: Only in dev.\n"
        "      glyph: D\n"
        "      fields: []\n"
        "      body_template: '## Dev'\n",
    )
    _note(
        dev_run, "sase.md", "# SASE\n\nDev generated rules.", kind="core", priority=10
    )
    _note(
        dev_run,
        "dev_core.md",
        "# Dev Core\n\nRunning dev core.\n\n"
        'Read `sase memory read rules.md -r "<why>"` first.',
        kind="core",
    )
    _note(dev_run, "rules.md", "# Dev Rules\n\nRunning dev rules.")
    _note(home, "home_core.md", "# Home Core\n\nAlways in home.", kind="core")
    _note(home, "vault.md", "# Home Vault\n\nHome reference note.")
    _web(home, "tips", {"tip": ("Home tip.", "Home tip body.")}, loading="always")
    return fixture


def test_fixture_project_view_order_contents_and_commands(env: _Fixture) -> None:
    _seed_full_project(env.bob, marker="registered")

    code, out, err = env.run(
        "read", "-p", "bob-cli", "AGENTS.md", "-r", "Need bob rules"
    )
    assert (code, err) == (0, "")

    # 1. Project & checkout line, then left-out line.
    assert out.startswith(
        f"Memory of +bob-cli, read from its registered checkout: {env.bob}\n\n"
        "Left out (already in your SASE instructions): "
        "sase.md, sase_artifacts.md, sase_beads.md, sase_sizes.md, "
        "and standard task types.\n"
    )

    # Sections appear in exact required order (2 -> 3 -> 4 -> 5 -> 6).
    positions = [
        out.index("## Linked Repositories"),
        out.index("## Core Memory"),
        out.index("### Architecture (architecture)"),
        out.index("### Gotchas (gotchas)"),
        out.index("## Reference Memory"),
        out.index("## Memory Webs"),
        out.index("### Decisions (decisions)"),
        out.index("### Glossary Terms (glossary)"),
        out.index("## Custom Task Types"),
    ]
    assert positions == sorted(positions)

    # Every authored item appears.
    assert "`bob-plugins`: Obsidian plugins for bob (registered)." in out
    assert "`bob-cli--research`: Durable bob research reports." in out
    assert "bob-core" not in out  # auto_clone: true is skipped like sase.md
    assert "Bob architecture (registered)." in out
    assert "Never edit Cargo.toml versions (registered)." in out
    assert "1. **`cli_rules.md`** - Read when adding bob CLI flags." in out
    assert "2. **`docs.md`** - Read before changing bob docs." in out
    assert "docs_child.md" not in out  # nested child stays under docs.md
    assert "Preamble for decisions." in out
    assert "**Roster on demand.** This web's 2 records are not listed here." in out
    assert "ON_DISK_ROSTER_SHOULD_NOT_PRINT" not in out
    assert "Preamble for glossary." in out
    assert "**GLOSSARY:** capture" in out
    assert (
        "1. **Release** (`release`) - Cut and verify a registered release branch."
        in out
    )
    assert "2. **Vault sync** (`vault_sync`) - Sync the Obsidian vault safely." in out

    # No generated note body, standard task type, non-agent-creatable type, reader note,
    # or home memory leaks in.
    for forbidden in (
        "Shared generated SASE rules",
        "Generated artifact docs",
        "Generated bead docs",
        "Generated size docs",
        "Builtin bug",
        "Non-agent-creatable internal type",
        "Dev Only",
        "dev_only",
        "Running dev core",
        "Home Core",
        "Home Vault",
        "Home tip",
    ):
        assert forbidden not in out

    # Every command printed in the view, authored or generated, reaches bob-cli's
    # memory when pasted unchanged. Only the home note's command has no `-p`.
    commands = _COMMAND.findall(out)
    assert len(commands) == 13, commands
    expected_snippets = {
        "cli_rules.md": "Bob CLI rules (registered).",
        "docs.md": "Bob docs rules (registered).",
        "roster:decisions": "Alpha decision summary.",
        "decisions:alpha": "Alpha body (registered).",
        "decisions:beta": "Beta body (registered).",
        "glossary:capture": "Capture body (registered).",
        "task_types:release": "Release strand body (registered).",
        "vault.md": "Home reference note.",
    }
    unqualified = [command for command in commands if " -p bob-cli" not in command]
    assert unqualified == ['sase memory read vault.md -r "<why>"']
    assert all(command.count(" -p ") <= 1 for command in commands)
    assert 'sase memory read -p bob-cli\nroster:decisions -r "<why>"' in commands
    for raw_command in commands:
        pasted = raw_command.replace("decisions:<keyword>", "decisions:alpha").replace(
            "glossary:<keyword>", "glossary:capture"
        )
        paste_code, paste_out, paste_err = env.paste(pasted)
        assert (paste_code, paste_err) == (0, ""), (pasted, paste_out, paste_err)
        matched = next(key for key in expected_snippets if key in pasted.split())
        assert expected_snippets[matched] in paste_out

    # Opening a checkout with different text wins over the registered one.
    opened = env.dev_run / "sase" / "repos" / "external" / "projects" / "bob-cli"
    _seed_full_project(opened, marker="opened")
    record_opened_external_repo("bob-cli", str(opened), reason="edit bob")
    code, opened_out, err = env.run("show", "-p", "bob-cli", "AGENTS.md")
    assert (code, err) == (0, "")
    assert opened_out.startswith(
        f"Memory of +bob-cli, read from the checkout you opened: {opened}\n"
    )
    assert "Bob architecture (opened)." in opened_out
    assert "Bob architecture (registered)." not in opened_out


@pytest.mark.parametrize(
    ("authored", "qualified"),
    [
        # Inline code, whole or wrapped, with every kind of selector.
        ("`sase memory read docs.md`", "`sase memory read -p bob docs.md`"),
        ("`sase memory show decisions`", "`sase memory show -p bob decisions`"),
        ("`sase memory read`", "`sase memory read -p bob`"),
        (
            'Run ``sase memory read glossary:<term> [<term> ...] -r "<why>"`` now.',
            "Run ``sase memory read -p bob glossary:<term> [<term> ...] "
            '-r "<why>"`` now.',
        ),
        (
            "> `sase memory\n> read docs.md`",
            "> `sase memory\n> read -p bob docs.md`",
        ),
        (
            "`sase memory read a.md && sase memory read b.md`",
            "`sase memory read -p bob a.md && sase memory read -p bob b.md`",
        ),
        ("`sase memory read tips:tip a.md`", "`sase memory read -p bob tips:tip a.md`"),
        # Fenced blocks and prose.
        (
            "```bash\nsase memory read a.md  # rules\nsase memory log\n"
            "sase memory show \\\n  b.md\n```\n",
            "```bash\nsase memory read -p bob a.md  # rules\nsase memory log\n"
            "sase memory show -p bob \\\n  b.md\n```\n",
        ),
        (
            "Run sase memory read docs.md before editing.",
            "Run sase memory read -p bob docs.md before editing.",
        ),
        # Already addressed, home only, or not a command at all.
        ("`sase memory read -p dev docs.md`", None),
        ("`sase memory show docs.md --project=dev`", None),
        ("`(cd /x && sase memory read docs.md)`", None),
        ('`sase memory read vault.md roster:tips -r "see docs.md"`', None),
        ("`sase memory read tips:<tip> [<tip> ...]`", None),
        ("`sase memory log --path docs.md`", None),
        ("`sase memory read/show`", None),
        ("Every sase memory read is audited.", None),
        ("A sase memory note in docs.md is stale.", None),
    ],
)
def test_authored_commands_are_qualified(authored: str, qualified: str | None) -> None:
    commands = MemoryCommands(
        foreign=True,
        project_ref="bob",
        home_notes=frozenset({"sase/memory/vault.md"}),
        home_webs=frozenset({"tips"}),
    )
    expected = authored if qualified is None else qualified
    assert _qualify_text(authored, commands) == expected
    assert _qualify_text(expected, commands) == expected


def test_authored_commands_run_from_the_checkout_without_a_working_ref() -> None:
    commands = MemoryCommands(foreign=True, checkout=Path("/work/bob cli"))
    authored = (
        "Run `sase memory read\ndocs.md` or sase memory show a.md, then:\n\n"
        "```\nsase memory read b.md  # why\n```\n"
    )
    expected = (
        "Run `(cd '/work/bob cli' && sase memory read\ndocs.md)` or "
        "(cd '/work/bob cli' && sase memory show a.md), then:\n\n"
        "```\n(cd '/work/bob cli' && sase memory read b.md)  # why\n```\n"
    )
    assert _qualify_text(authored, commands) == expected
    assert _qualify_text(expected, commands) == expected


def test_sase_template_override_counts_sase_md_as_authored(env: _Fixture) -> None:
    _write(
        env.bob / "sase" / "sase.yml",
        "is_sase_managed: true\nmemory:\n  sase_template: templates/custom_sase.md\n",
    )
    _write(
        env.bob / "templates" / "custom_sase.md",
        "# Custom SASE Rules\n\nProject {{ project_name }} custom template.\n{{ linked_repo_entries }}\n",
    )
    sase_md = _note(
        env.bob,
        "sase.md",
        "# Custom SASE Rules\n\nAuthored via template override.",
        kind="core",
        priority=10,
    )
    _note(env.bob, "sase_beads.md", "# Beads\n\nGenerated bead docs.")
    _note(env.bob, "gotchas.md", "# Gotchas\n\nBob gotchas.", kind="core")

    code, out, err = env.run(
        "read", "-p", "bob-cli", "AGENTS.md", "-r", "custom sase.md"
    )
    assert (code, err) == (0, "")
    assert "Left out (already in your SASE instructions): sase_beads.md." in out
    assert "### Custom SASE Rules (sase)" in out
    assert "Authored via template override." in out
    assert "### Gotchas (gotchas)" in out

    (event,) = read_memory_read_events(log_path=memory_read_log_path("gh_me__dev"))
    assert dict(event.included_blob_oids)["sase.md"] == git_blob_oid(
        sase_md.read_bytes()
    )

    # Also works when sase_template is configured and sase.md is not yet on disk.
    sase_md.unlink()
    code, fallback_out, err = env.run("show", "-p", "bob-cli", "AGENTS.md")
    assert (code, err) == (0, "")
    assert "Project bob-cli custom template." in fallback_out


def test_repo_without_sase_memory_prints_agents_md_unchanged(env: _Fixture) -> None:
    clone = env.dev_run / "sase" / "repos" / "linked" / "sase-core"
    raw_content = "# sase-core\n\nKeep Rust domain logic here.\n"
    agents_file = clone / "AGENTS.md"
    _write(agents_file, raw_content)
    env.monkeypatch.setenv(
        "SASE_LINKED_REPOS_JSON",
        json.dumps(
            [
                {
                    "name": "sase-core",
                    "kind": "linked",
                    "primary_dir": str(env.root / "primary" / "sase-core"),
                }
            ]
        ),
    )
    record_opened_linked_repo("sase-core", str(clone), reason="rust work")

    code, out, err = env.run(
        "read", "-p", "sase-core", "AGENTS.md", "-r", "Read sase-core rules"
    )
    assert (code, err) == (0, "")
    assert out == (
        f"Memory of sase-core (linked repo), read from the checkout you opened: {clone}\n"
        f"\n{raw_content}"
    )
    assert "Left out" not in out

    (event,) = read_memory_read_events(log_path=memory_read_log_path("gh_me__dev"))
    assert event.schema_version == 3
    assert event.kind == "note"
    assert event.canonical_path == "AGENTS.md"
    assert event.resolved_path == str(agents_file.resolve())
    assert event.blob_oid == git_blob_oid(raw_content.encode("utf-8"))
    assert event.included_blob_oids == ()
    assert event.included_targets == ()
    assert event.frontmatter_stripped is False
    assert event.byte_count == len(raw_content.encode("utf-8"))
    assert event.target_project == "sase-core"
    assert event.target_kind == "linked"
    assert event.target_root == str(clone.resolve())
    assert not (env.sase_home / "projects" / "sase-core").exists()

    # Missing AGENTS.md in a repo without sase/memory/ fails cleanly without logging.
    agents_file.unlink()
    code, missing_out, missing_err = env.run(
        "read", "-p", "sase-core", "AGENTS.md", "-r", "missing"
    )
    assert code == 1
    assert missing_out == ""
    assert "AGENTS.md does not exist" in missing_err
    assert (
        len(read_memory_read_events(log_path=memory_read_log_path("gh_me__dev"))) == 1
    )


def test_own_project_read_refuses_and_show_works(env: _Fixture) -> None:
    for argv in (
        ("read", "AGENTS.md", "-r", "own bare"),
        ("read", "-p", "dev", "AGENTS.md", "-r", "own explicit"),
        ("read", "AGENTS.md", "rules.md", "-r", "own batch"),
    ):
        code, out, err = env.run(*argv)
        assert code == 1, argv
        assert out == "", argv
        assert "already in your instructions" in err, argv

    assert not memory_read_log_path("gh_me__dev").exists()

    for show_argv in (("show", "AGENTS.md"), ("show", "-p", "dev", "AGENTS.md")):
        code, out, err = env.run(*show_argv)
        assert (code, err) == (0, ""), show_argv
        assert out.startswith(f"Memory of dev, read from {env.dev_run}\n")
        assert "Left out (already in your SASE instructions): sase.md." in out
        assert "Running dev core." in out
        assert 'Read `sase memory read rules.md -r "<why>"` first.' in out
        assert "1. **`rules.md`**" in out
        assert "Dev Only" in out
        assert " -p " not in out
    assert not memory_read_log_path("gh_me__dev").exists()


def test_agents_md_batches_with_other_selectors_and_deduplicates(env: _Fixture) -> None:
    paths = _seed_full_project(env.bob)

    code, out, err = env.run(
        "read", "-p", "bob-cli", "AGENTS.md", "roster:decisions", "-r", "plan work"
    )
    assert (code, err) == (0, "")
    assert out.index("---------- MEMORY FILE: AGENTS.md") < out.index(
        "---------- MEMORY ROSTER: decisions"
    )
    assert "Alpha decision summary." in out

    (event,) = read_memory_read_events(log_path=memory_read_log_path("gh_me__dev"))
    assert event.kind == "web"
    assert event.canonical_path == "AGENTS.md"
    assert event.resolved_targets == ("AGENTS.md", "roster:decisions")
    assert event.target_project == "gh_me__bob-cli"
    oids = dict(event.included_blob_oids)
    assert oids["AGENTS.md"] == git_blob_oid(paths["agents"].read_bytes())
    assert oids["gotchas.md"] == git_blob_oid(paths["gotchas"].read_bytes())
    assert oids["decisions.md"] == git_blob_oid(paths["decisions"].read_bytes())

    # Reverse selector order preserves requested print order.
    code, rev_out, err = env.run("show", "-p", "bob-cli", "docs.md", "AGENTS.md")
    assert (code, err) == (0, "")
    assert rev_out.index("---------- MEMORY FILE: docs.md") < rev_out.index(
        "---------- MEMORY FILE: AGENTS.md"
    )

    # Duplicate AGENTS.md collapses to one view.
    code, dup_out, err = env.run("show", "-p", "bob-cli", "AGENTS.md", "AGENTS.md")
    assert (code, err) == (0, "")
    assert dup_out.count("## Core Memory") == 1


def test_audit_row_blob_oids_lane_target_query_and_report_replay(env: _Fixture) -> None:
    paths = _seed_full_project(env.bob)
    catalog = ProjectTagCatalog(
        targets=(
            ProjectTagTarget("gh_me__dev", "dev", accent="#1485A1"),
            ProjectTagTarget("gh_me__bob-cli", "bob-cli", accent="#CA545A"),
        )
    )
    env.monkeypatch.setattr(
        "sase.ace.tui.memory_project_chip.peek_project_tag_catalog", lambda: catalog
    )

    code, _out, err = env.run(
        "read", "-p", "bob-cli", "AGENTS.md", "-r", "Change the capture queue"
    )
    assert (code, err) == (0, "")

    assert not memory_read_log_path("gh_me__bob-cli").exists()
    (event,) = read_memory_read_events(log_path=memory_read_log_path("gh_me__dev"))
    assert event.schema_version == 3
    assert event.kind == "note"
    assert event.canonical_path == "AGENTS.md"
    assert event.resolved_path == str(paths["agents"].resolve())
    assert event.resolved_targets == ("AGENTS.md",)
    assert event.included_targets == (
        "architecture.md",
        "gotchas.md",
        "decisions.md",
        "glossary.md",
    )
    assert event.blob_oid == git_blob_oid(paths["agents"].read_bytes())
    assert dict(event.included_blob_oids) == {
        "AGENTS.md": git_blob_oid(paths["agents"].read_bytes()),
        "architecture.md": git_blob_oid(paths["arch"].read_bytes()),
        "gotchas.md": git_blob_oid(paths["gotchas"].read_bytes()),
        "decisions.md": git_blob_oid(paths["decisions"].read_bytes()),
        "glossary.md": git_blob_oid(paths["glossary"].read_bytes()),
    }
    assert event.target_project == "gh_me__bob-cli"
    assert event.target_kind == "project"
    assert event.target_root == str(env.bob.resolve())

    # Round-trips through the Rust target-reads query for bob-cli.
    bob_reads = query_memory_target_reads(memory_read_target_for_project("bob-cli"))
    assert len(bob_reads.reads) == 1
    assert bob_reads.reads[0].event.canonical_path == "AGENTS.md"
    assert bob_reads.summaries[0].canonical_path == "AGENTS.md"
    assert bob_reads.summaries[0].foreign_read_count == 1

    # Appears in the reading agent's MEMORY lane with +bob-cli chip.
    dev_agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="dev",
        project_file=str(env.sase_home / "projects" / "gh_me__dev" / "gh_me__dev.sase"),
        status="DONE",
        start_time=datetime(2026, 12, 29, 12, 0, 0),
        raw_suffix="20261229-120000",
        agent_name="agent-a",
        workspace_dir=str(env.dev_run),
        artifacts_dir=str(env.artifacts),
    )
    loaded = load_memory_reads_for_agent_context(dev_agent)
    assert len(loaded) == 1
    lane = Text()
    append_agent_context_section(lane, memory_reads=loaded)
    assert "+bob-cli  AGENTS.md" in lane.plain
    assert "Change the capture queue" in lane.plain

    # Replays cleanly in memory_read_report and translates in history selectors.
    report = _build_memory_read_report(
        MemoryReadReportSpec(
            event=event, agent_label=None, report_path=str(env.root / "report.md")
        )
    )
    assert "sase memory show -p bob-cli AGENTS.md --format markdown" in report
    assert "## Versions read" in report
    assert "- **AGENTS.md**: `blob:" in report
    assert "- **gotchas.md**: `blob:" in report
    assert "Never edit Cargo.toml versions (registered)." in report
    assert memory_read_file_paths(event) == (str(paths["agents"].resolve()),)
    assert translate_history_selector("AGENTS.md", env.bob) == "AGENTS.md"


def test_json_and_rich_formats_for_trimmed_raw_and_batch(env: _Fixture) -> None:
    _seed_full_project(env.bob)

    # Single trimmed JSON.
    code, out, err = env.run("show", "-p", "bob-cli", "AGENTS.md", "-f", "json")
    assert (code, err) == (0, "")
    payload = json.loads(out)
    assert payload["canonical_path"] == "AGENTS.md"
    assert payload["mode"] == "trimmed"
    assert payload["target"]["name"] == "bob-cli"
    assert payload["omitted"] == [
        "sase.md",
        "sase_artifacts.md",
        "sase_beads.md",
        "sase_sizes.md",
        "standard task types",
    ]
    assert [repo["name"] for repo in payload["linked_repos"]] == [
        "bob-plugins",
        "bob-cli--research",
    ]
    assert [note["canonical_path"] for note in payload["core_notes"]] == [
        "architecture.md",
        "gotchas.md",
    ]
    assert [ref["canonical_path"] for ref in payload["reference_notes"]] == [
        "cli_rules.md",
        "docs.md",
    ]
    assert all(" -p bob-cli " in ref["command"] for ref in payload["reference_notes"])
    assert [web["slug"] for web in payload["webs"]] == ["decisions", "glossary"]
    assert "sase memory read -p bob-cli\nroster:decisions" in payload["webs"][0]["body"]
    assert "sase memory read -p bob-cli docs.md" in payload["core_notes"][0]["body"]
    assert payload["webs"][0]["roster_loading"] == "on_demand"
    assert "roster:decisions" in payload["webs"][0]["roster_command"]
    assert [tt["slug"] for tt in payload["custom_task_types"]] == [
        "release",
        "vault_sync",
    ]

    # Batch JSON includes agents_view alongside rosters.
    code, batch_out, err = env.run(
        "show", "-p", "bob-cli", "AGENTS.md", "roster:decisions", "-f", "json"
    )
    assert (code, err) == (0, "")
    batch_payload = json.loads(batch_out)
    assert batch_payload["agents_view"]["mode"] == "trimmed"
    assert batch_payload["rosters"][0]["web"] == "decisions"
    assert batch_payload["target"]["name"] == "bob-cli"

    # Rich format renders trimmed view cleanly.
    console = Console(width=120, no_color=True, record=True)
    code, _out, err = env.run(
        "show", "-p", "bob-cli", "AGENTS.md", "-f", "rich", console=console
    )
    assert (code, err) == (0, "")
    rich_text = console.export_text()
    assert "Memory of +bob-cli" in rich_text
    assert "AGENTS.md" in rich_text
    assert "trimmed view" in rich_text
    assert "Never edit Cargo.toml versions" in rich_text
    assert "sase memory read -p bob-cli roster:decisions" in rich_text
    assert "sase memory read roster:decisions" not in rich_text

    # Raw repo JSON and Rich formats.
    raw_repo = env.dev_run / "sase" / "repos" / "external" / "plain"
    _write(raw_repo / "AGENTS.md", "# Plain Repo\n\nHand-written rules.\n")
    record_opened_external_repo("plain", str(raw_repo), reason="inspect")

    code, raw_json, err = env.run("show", "-p", "plain", "AGENTS.md", "-f", "json")
    assert (code, err) == (0, "")
    raw_payload = json.loads(raw_json)
    assert raw_payload["mode"] == "raw"
    assert raw_payload["omitted"] == []
    assert raw_payload["body"] == "# Plain Repo\n\nHand-written rules.\n"

    raw_console = Console(width=120, no_color=True, record=True)
    code, _out, err = env.run(
        "show", "-p", "plain", "AGENTS.md", "-f", "rich", console=raw_console
    )
    assert (code, err) == (0, "")
    raw_rich = raw_console.export_text()
    assert "raw file" in raw_rich
    assert "Hand-written rules." in raw_rich


def test_running_inside_other_checkout_reads_agents_md_under_reader(
    env: _Fixture,
) -> None:
    _seed_full_project(env.bob)
    env.monkeypatch.chdir(env.bob)

    code, out, err = env.run("read", "AGENTS.md", "-r", "inside bob checkout")
    assert (code, err) == (0, "")
    assert out.startswith(
        f"Memory of +bob-cli, read from the current directory: {env.bob}\n"
    )
    assert "sase memory read -p bob-cli docs.md" in out

    (event,) = read_memory_read_events(log_path=memory_read_log_path("gh_me__dev"))
    assert event.project == "dev"
    assert event.canonical_path == "AGENTS.md"
    assert event.target_project == "gh_me__bob-cli"
    assert event.target_root == str(env.bob.resolve())
