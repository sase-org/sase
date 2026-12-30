"""Shared project builders and environment for the ``AGENTS.md`` view tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import json
from pathlib import Path
import re
import shlex

import pytest
from rich.console import Console

from sase.ace.tui import memory_reads as memory_reads_module
from sase.main.parser import create_parser
from sase.memory.cli_read import handle_memory_read_command
from sase.memory.cli_show import handle_memory_show_command

from .helpers import write_file


def write_note(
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
    write_file(path, "\n".join(lines) + f"\n{body.rstrip()}\n")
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
    write_file(descriptor, "\n".join(header_lines) + "\n" + body)
    for strand_slug, (summary, strand_body) in strands.items():
        write_file(
            root / "sase" / "memory" / slug / f"{strand_slug}.md",
            f"---\nkeyword: {strand_slug}\nsummary: {summary}\n---\n{strand_body}\n",
        )
    return descriptor


@dataclass(frozen=True)
class AgentsViewEnv:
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
        write_file(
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


def seed_full_project(root: Path, *, marker: str = "registered") -> dict[str, Path]:
    """Seed a full SASE project with authored + generated notes, webs, repos, and task types."""
    paths: dict[str, Path] = {}
    paths["agents"] = root / "AGENTS.md"
    write_file(paths["agents"], f"# Bob CLI ({marker})\n\nFull rendered AGENTS.md.\n")
    write_file(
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
    write_file(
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
    write_note(
        root,
        "sase.md",
        "# SASE\n\nShared generated SASE rules.",
        kind="core",
        priority=10,
    )
    write_note(root, "sase_artifacts.md", "# Artifacts\n\nGenerated artifact docs.")
    write_note(root, "sase_beads.md", "# Beads\n\nGenerated bead docs.")
    write_note(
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
    paths["arch"] = write_note(
        root,
        "architecture.md",
        f"# Architecture\n\nBob architecture ({marker}).\n\n"
        'Read `sase memory read docs.md -r "<why>"` before changing it.',
        kind="core",
        priority=15,
    )
    paths["gotchas"] = write_note(
        root,
        "gotchas.md",
        f"# Gotchas\n\nNever edit Cargo.toml versions ({marker}).\n\n"
        'Read `sase memory read -p bob-cli cli_rules.md -r "<why>"` for flags\n'
        'and `sase memory read vault.md -r "<why>"` for the vault.',
        kind="core",
        priority=20,
    )

    # Authored reference notes (two top-level + one nested child).
    write_note(
        root,
        "cli_rules.md",
        f"# CLI Rules\n\nBob CLI rules ({marker}).",
        description="Read when adding bob CLI flags.",
    )
    write_note(
        root,
        "docs.md",
        f"# Docs\n\nBob docs rules ({marker}).",
        description=(
            "Read before changing bob docs. Terms are in "
            "`sase memory show glossary:capture`."
        ),
    )
    write_note(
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
) -> AgentsViewEnv:
    home = tmp_path / "home"
    home.mkdir()
    sase_home = tmp_path / "sase-home"
    artifacts = sase_home / "projects" / "gh_me__dev" / "artifacts" / "ace-run" / "1"
    artifacts.mkdir(parents=True)
    dev_run = tmp_path / "workspaces" / "dev_3"
    dev_run.mkdir(parents=True)
    fixture = AgentsViewEnv(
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
    write_file(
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
    write_note(
        dev_run, "sase.md", "# SASE\n\nDev generated rules.", kind="core", priority=10
    )
    write_note(
        dev_run,
        "dev_core.md",
        "# Dev Core\n\nRunning dev core.\n\n"
        'Read `sase memory read rules.md -r "<why>"` first.',
        kind="core",
    )
    write_note(dev_run, "rules.md", "# Dev Rules\n\nRunning dev rules.")
    write_note(home, "home_core.md", "# Home Core\n\nAlways in home.", kind="core")
    write_note(home, "vault.md", "# Home Vault\n\nHome reference note.")
    _web(home, "tips", {"tip": ("Home tip.", "Home tip body.")}, loading="always")
    return fixture
