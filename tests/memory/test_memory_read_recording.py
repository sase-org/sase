"""Tests for filing audited memory reads once, under the reader's log."""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path

import pytest
from rich.console import Console, RenderableType
from rich.text import Text

from sase.ace.tui import memory_reads as memory_reads_module
from sase.ace.tui.memory_panel_catalog import (
    MemoryRailNode,
    MemoryScopeRef,
    invalidate_memory_scope,
    load_memory_scope_snapshot,
)
from sase.ace.tui.memory_reads import load_memory_reads_for_agent_context
from sase.ace.tui.modals.memory_panel_rendering_card import note_read_summary
from sase.ace.tui.modals.memory_panel_web_rendering import build_rail_node_card_meta
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.widgets.prompt_panel._agent_context import (
    append_agent_context_section,
)
from sase.linked_repos import record_opened_external_repo
from sase.main.parser import create_parser
from sase.memory.cli_read import handle_memory_read_command
from sase.memory.read_log import (
    HOME_MEMORY_OWNER,
    memory_read_log_path,
    memory_read_owner,
    read_memory_read_events,
)
from sase.memory.target_reads import (
    home_memory_read_target,
    memory_read_target_for_project,
    query_memory_target_reads,
)
from sase.project_tags.catalog import ProjectTagCatalog, ProjectTagTarget


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _note(root: Path, name: str, body: str, *, kind: str = "reference") -> None:
    parent = "" if kind == "core" else "parent: AGENTS.md\n"
    _write(
        root / "sase" / "memory" / name,
        f"---\ntype: {kind}\n{parent}description: About {name}.\n---\n{body}\n",
    )


def _web(root: Path, slug: str, strands: dict[str, str]) -> None:
    _write(
        root / "sase" / "memory" / f"{slug}.md",
        "---\nweb: true\nroster: list\nroster_label: RECORDS\n"
        f"strand_noun: record\ndescription: The {slug}.\n---\n\nPreamble.\n",
    )
    for strand, body in strands.items():
        _write(
            root / "sase" / "memory" / slug / f"{strand}.md",
            f"---\nkeyword: {strand}\nsummary: About {strand}.\n---\n{body}\n",
        )


def _plain(renderable: RenderableType) -> str:
    console = Console(width=160, no_color=True, legacy_windows=False)
    with console.capture() as capture:
        console.print(renderable)
    return capture.get()


def _run_read(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    args = create_parser().parse_args(["memory", "read", *argv])
    capsys.readouterr()
    code = 0
    try:
        handle_memory_read_command(args)
    except SystemExit as exc:
        code = int(exc.code or 0)
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _seed_two_projects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> dict[str, Path]:
    home = tmp_path / "home"
    home.mkdir()
    sase_home = tmp_path / "sase-home"
    dev_primary = tmp_path / "primary" / "dev"
    bob_primary = tmp_path / "primary" / "bob-cli"
    dev_run = tmp_path / "workspaces" / "dev_3"
    artifacts = sase_home / "projects" / "gh_me__dev" / "artifacts" / "ace-run" / "1"
    for directory in (dev_primary, bob_primary, dev_run, artifacts):
        directory.mkdir(parents=True, exist_ok=True)
    for key, name, checkout in (
        ("gh_me__dev", "dev", dev_primary),
        ("gh_me__bob-cli", "bob-cli", bob_primary),
    ):
        _write(
            sase_home / "projects" / key / f"{key}.sase",
            f"WORKSPACE_DIR: {checkout}\nPROJECT_NAME: {name}\n",
        )
    _note(dev_run, "rules.md", "running dev rules")
    _note(bob_primary, "docs.md", "registered bob docs")
    _note(home, "vault.md", "home vault")

    monkeypatch.setenv("SASE_HOME", str(sase_home))
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("SASE_AGENT_NAME", "agent-a")
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(artifacts))
    monkeypatch.setenv("SASE_ACTIVE_PROJECT_DIR", str(dev_run))
    monkeypatch.delenv("SASE_AGENT_PROJECT_FILE", raising=False)
    monkeypatch.chdir(dev_run)
    memory_reads_module._memory_reads_cache.clear()
    memory_reads_module._memory_reads_context_cache.clear()
    invalidate_memory_scope("gh_me__bob-cli")
    return {
        "home": home,
        "sase_home": sase_home,
        "dev_primary": dev_primary,
        "bob_primary": bob_primary,
        "dev_run": dev_run,
        "artifacts": artifacts,
    }


def test_cross_project_read_files_once_under_reader_and_surfaces_in_lane_and_card(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = _seed_two_projects(tmp_path, monkeypatch)
    catalog = ProjectTagCatalog(
        targets=(
            ProjectTagTarget("gh_me__dev", "dev", accent="#1485A1"),
            ProjectTagTarget("gh_me__bob-cli", "bob-cli", accent="#CA545A"),
        )
    )
    monkeypatch.setattr(
        "sase.ace.tui.memory_project_chip.peek_project_tag_catalog", lambda: catalog
    )

    code, out, err = _run_read(
        capsys, "-p", "bob-cli", "docs.md", "-r", "Need bob docs"
    )

    assert (code, err) == (0, "")
    assert "registered bob docs" in out
    dev_log = memory_read_log_path("gh_me__dev")
    bob_log = memory_read_log_path("gh_me__bob-cli")
    assert not bob_log.exists()
    (raw_row,) = map(json.loads, dev_log.read_text(encoding="utf-8").splitlines())
    assert raw_row["schema_version"] == 3
    assert raw_row["kind"] == "note"
    assert raw_row["project"] == "dev"
    assert raw_row["target_project"] == "gh_me__bob-cli"
    assert raw_row["target_kind"] == "project"
    assert raw_row["target_root"] == str(env["bob_primary"].resolve())
    assert raw_row["scope_origin"] == [["docs.md", "project"]]

    # The row appears in the reading agent's MEMORY lane with its +bob-cli chip.
    dev_agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="dev",
        project_file=str(
            env["sase_home"] / "projects" / "gh_me__dev" / "gh_me__dev.sase"
        ),
        status="DONE",
        start_time=datetime(2026, 12, 29, 12, 0, 0),
        raw_suffix="20261229-120000",
        agent_name="agent-a",
        workspace_dir=str(env["dev_run"]),
        artifacts_dir=str(env["artifacts"]),
    )
    loaded = load_memory_reads_for_agent_context(dev_agent)
    assert len(loaded) == 1
    assert loaded[0].owned_targets == (("gh_me__bob-cli", "docs.md"),)
    lane = Text()
    append_agent_context_section(lane, memory_reads=loaded)
    assert "1 read · 1 file · 1 other project" in lane.plain
    assert "+bob-cli  docs.md" in lane.plain
    assert "Need bob docs" in lane.plain

    # And it appears on bob-cli's Memory panel note card.
    bob_scope = MemoryScopeRef(
        kind="project",
        key="gh_me__bob-cli",
        display_name="bob-cli",
        content_root=str(env["bob_primary"]),
        memory_read_root=str(env["bob_primary"] / "sase" / "memory"),
        has_memory=True,
    )
    snapshot = load_memory_scope_snapshot(bob_scope)
    (note,) = snapshot.notes
    summary = note_read_summary(snapshot, note)
    assert summary is not None
    assert (summary.read_count, summary.foreign_read_count) == (1, 1)
    assert summary.last_reader_project == "gh_me__dev"
    card = _plain(
        build_rail_node_card_meta(
            snapshot, MemoryRailNode(note=note, depth=0), accent="blue"
        )
    )
    assert "1 · 1 from other projects (+dev 1)" in card
    assert "+dev agent-a · Need bob docs" in card


def test_reads_from_workspace_opened_checkout_and_home_all_file_under_reader(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = _seed_two_projects(tmp_path, monkeypatch)
    opened = env["dev_run"] / "sase" / "repos" / "external" / "projects" / "bob-cli"
    _note(opened, "docs.md", "opened bob docs")
    record_opened_external_repo("bob-cli", str(opened), reason="work")
    projects_dir = env["sase_home"] / "projects"
    before_folders = {entry.name for entry in projects_dir.iterdir()}

    for directory, argv in (
        (env["dev_run"], ("-p", "bob-cli", "docs.md", "-r", "from workspace")),
        (opened, ("-p", "bob-cli", "docs.md", "-r", "from opened with -p")),
        (opened, ("docs.md", "-r", "from opened bare")),
        (env["home"], ("-p", "bob-cli", "docs.md", "-r", "from home")),
    ):
        monkeypatch.chdir(directory)
        code, out, err = _run_read(capsys, *argv)
        assert (code, err) == (0, ""), argv
        assert "opened bob docs" in out

    events = read_memory_read_events(log_path=memory_read_log_path("gh_me__dev"))
    assert len(events) == 4
    for event in events:
        assert event.project == "dev"
        assert event.target_project == "gh_me__bob-cli"
        assert event.target_kind == "project"
        assert event.target_root == str(opened.resolve())
        assert event.scope_origin == (("docs.md", "project"),)
    assert not memory_read_log_path("gh_me__bob-cli").exists()
    assert {entry.name for entry in projects_dir.iterdir()} == before_folders


def test_failed_write_prints_nothing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _seed_two_projects(tmp_path, monkeypatch)
    dev_log = memory_read_log_path("gh_me__dev")
    dev_log.mkdir(parents=True, exist_ok=True)

    for argv in (
        ("rules.md", "-r", "own read"),
        ("-p", "bob-cli", "docs.md", "-r", "foreign read"),
    ):
        code, out, err = _run_read(capsys, *argv)
        assert code == 1
        assert out == ""
        assert "sase memory read:" in err


def test_home_reads_record_scope_origin_and_credit_home_without_target_fields(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = _seed_two_projects(tmp_path, monkeypatch)
    _web(env["home"], "tips", {"alpha": "home tip body"})

    for directory, argv in (
        (env["dev_run"], ("vault.md", "-r", "from workspace")),
        (env["bob_primary"], ("vault.md", "-r", "from bob checkout")),
        (env["home"], ("vault.md", "-r", "from home")),
    ):
        monkeypatch.chdir(directory)
        code, out, err = _run_read(capsys, *argv)
        assert (code, err) == (0, ""), argv
        assert "home vault" in out

    monkeypatch.chdir(env["home"])
    code, out, err = _run_read(
        capsys, "tips:alpha", "roster:tips", "-r", "home web from home"
    )
    assert (code, err) == (0, "")
    assert "home tip body" in out

    monkeypatch.chdir(env["dev_run"])
    code, out, err = _run_read(
        capsys, "rules.md", "vault.md", "-r", "mixed own and home"
    )
    assert (code, err) == (0, "")
    assert "running dev rules" in out and "home vault" in out

    dev_log = memory_read_log_path("gh_me__dev")
    raw_rows = [
        json.loads(line) for line in dev_log.read_text(encoding="utf-8").splitlines()
    ]
    assert len(raw_rows) == 5
    for raw in raw_rows:
        assert raw["project"] == "dev"
        assert not [key for key in raw if key.startswith("target_")]

    events = read_memory_read_events(log_path=dev_log)
    for event in events[:3]:
        assert event.scope_origin == (("vault.md", "home"),)
        assert memory_read_owner(event, "vault.md") == HOME_MEMORY_OWNER
    assert dict(events[3].scope_origin) == {
        "tips:alpha": "home",
        "roster:tips": "home",
    }
    assert dict(events[4].scope_origin) == {
        "rules.md": "project",
        "vault.md": "home",
    }

    home_reads = query_memory_target_reads(home_memory_read_target())
    assert len(home_reads.reads) == 5
    bob_reads = query_memory_target_reads(memory_read_target_for_project("bob-cli"))
    assert bob_reads.reads == ()


def test_own_read_project_file_agent_external_repo_and_foreign_batch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    env = _seed_two_projects(tmp_path, monkeypatch)
    _web(env["bob_primary"], "facts", {"alpha": "bob fact"})
    ext = env["dev_run"] / "sase" / "repos" / "external" / "click"
    _note(ext, "docs.md", "click docs")
    record_opened_external_repo("pallets__click", str(ext), reason="inspect")

    # Own read leaves target_* out of the JSON row.
    code, _, err = _run_read(capsys, "-p", "dev", "rules.md", "-r", "own")
    assert (code, err) == (0, "")

    # Unregistered external repo records target_kind="external" without creating a log dir.
    code, out, err = _run_read(
        capsys, "-p", "pallets__click", "docs.md", "-r", "external"
    )
    assert (code, err) == (0, "")
    assert "click docs" in out
    assert not (env["sase_home"] / "projects" / "pallets__click").exists()

    # Foreign batch read carries target_* fields too.
    code, _, err = _run_read(
        capsys, "-p", "bob-cli", "docs.md", "roster:facts", "-r", "foreign batch"
    )
    assert (code, err) == (0, "")

    # SASE_AGENT_PROJECT_FILE fallback (without SASE_ARTIFACTS_DIR) still files under dev.
    monkeypatch.delenv("SASE_ARTIFACTS_DIR")
    monkeypatch.setenv(
        "SASE_AGENT_PROJECT_FILE",
        str(env["sase_home"] / "projects" / "gh_me__dev" / "gh_me__dev.sase"),
    )
    monkeypatch.chdir(env["home"])
    code, _, err = _run_read(
        capsys, "-p", "bob-cli", "docs.md", "-r", "via project file"
    )
    assert (code, err) == (0, "")

    dev_log = memory_read_log_path("gh_me__dev")
    raw_rows = [
        json.loads(line) for line in dev_log.read_text(encoding="utf-8").splitlines()
    ]
    assert len(raw_rows) == 4
    assert not [key for key in raw_rows[0] if key.startswith("target_")]
    assert raw_rows[0]["scope_origin"] == [["rules.md", "project"]]
    assert (
        raw_rows[1]["target_project"],
        raw_rows[1]["target_kind"],
        raw_rows[1]["target_root"],
    ) == ("pallets__click", "external", str(ext.resolve()))
    assert (
        raw_rows[2]["target_project"],
        raw_rows[2]["target_kind"],
        raw_rows[2]["target_root"],
    ) == ("gh_me__bob-cli", "project", str(env["bob_primary"].resolve()))
    assert raw_rows[3]["project"] == "dev"
    assert raw_rows[3]["target_project"] == "gh_me__bob-cli"
