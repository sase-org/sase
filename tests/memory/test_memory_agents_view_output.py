"""Tests for batching, auditing, and formatting the ``AGENTS.md`` project-rules view."""

from __future__ import annotations

from datetime import datetime
import json

from rich.console import Console
from rich.text import Text

from sase.ace.tui.memory_reads import load_memory_reads_for_agent_context
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets.prompt_panel._agent_context import (
    append_agent_context_section,
)
from sase.linked_repos import record_opened_external_repo
from sase.memory.blob_oid import git_blob_oid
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

from ._agents_view_fixtures import (
    AgentsViewEnv,
    env as env,
    seed_full_project,
)
from .helpers import write_file


def test_agents_md_batches_with_other_selectors_and_deduplicates(
    env: AgentsViewEnv,
) -> None:
    paths = seed_full_project(env.bob)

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


def test_audit_row_blob_oids_lane_target_query_and_report_replay(
    env: AgentsViewEnv,
) -> None:
    paths = seed_full_project(env.bob)
    catalog = ProjectTagCatalog(
        targets=(
            ProjectTagTarget("gh_me__dev", "dev", accent="#1485A1"),
            ProjectTagTarget("gh_me__bob-cli", "bob-cli", accent="#CA545A"),
        )
    )
    env.monkeypatch.setattr(
        "sase.project_tags.catalog.peek_project_tag_catalog", lambda: catalog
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


def test_json_and_rich_formats_for_trimmed_raw_and_batch(env: AgentsViewEnv) -> None:
    seed_full_project(env.bob)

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
    write_file(raw_repo / "AGENTS.md", "# Plain Repo\n\nHand-written rules.\n")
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
