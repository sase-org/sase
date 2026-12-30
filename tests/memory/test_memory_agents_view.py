"""Tests for the audited, trimmed ``AGENTS.md`` project-rules view."""

from __future__ import annotations

import json
import re

from sase.linked_repos import record_opened_external_repo, record_opened_linked_repo
from sase.memory.blob_oid import git_blob_oid
from sase.memory.read_log import (
    memory_read_log_path,
    read_memory_read_events,
)

from ._agents_view_fixtures import (
    AgentsViewEnv,
    env as env,
    seed_full_project,
    write_note,
)
from .helpers import write_file

# Authored commands may wrap onto the next line inside their backticks.
_COMMAND = re.compile(r"\(cd [^)]*\)|sase\s+memory\s+(?:read|show)\s[^`)]*")


def test_fixture_project_view_order_contents_and_commands(env: AgentsViewEnv) -> None:
    seed_full_project(env.bob, marker="registered")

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
    seed_full_project(opened, marker="opened")
    record_opened_external_repo("bob-cli", str(opened), reason="edit bob")
    code, opened_out, err = env.run("show", "-p", "bob-cli", "AGENTS.md")
    assert (code, err) == (0, "")
    assert opened_out.startswith(
        f"Memory of +bob-cli, read from the checkout you opened: {opened}\n"
    )
    assert "Bob architecture (opened)." in opened_out
    assert "Bob architecture (registered)." not in opened_out


def test_sase_template_override_counts_sase_md_as_authored(env: AgentsViewEnv) -> None:
    write_file(
        env.bob / "sase" / "sase.yml",
        "is_sase_managed: true\nmemory:\n  sase_template: templates/custom_sase.md\n",
    )
    write_file(
        env.bob / "templates" / "custom_sase.md",
        "# Custom SASE Rules\n\nProject {{ project_name }} custom template.\n{{ linked_repo_entries }}\n",
    )
    sase_md = write_note(
        env.bob,
        "sase.md",
        "# Custom SASE Rules\n\nAuthored via template override.",
        kind="core",
        priority=10,
    )
    write_note(env.bob, "sase_beads.md", "# Beads\n\nGenerated bead docs.")
    write_note(env.bob, "gotchas.md", "# Gotchas\n\nBob gotchas.", kind="core")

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


def test_repo_without_sase_memory_prints_agents_md_unchanged(
    env: AgentsViewEnv,
) -> None:
    clone = env.dev_run / "sase" / "repos" / "linked" / "sase-core"
    raw_content = "# sase-core\n\nKeep Rust domain logic here.\n"
    agents_file = clone / "AGENTS.md"
    write_file(agents_file, raw_content)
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


def test_own_project_read_refuses_and_show_works(env: AgentsViewEnv) -> None:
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


def test_running_inside_other_checkout_reads_agents_md_under_reader(
    env: AgentsViewEnv,
) -> None:
    seed_full_project(env.bob)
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
