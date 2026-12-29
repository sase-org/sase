"""Tests for ``sase memory log`` rendering and filtering."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
import json
from io import StringIO
from pathlib import Path

import pytest
from rich.console import Console

from sase.memory.legacy_glossary_read_log import (
    GlossaryReadEvent,
    glossary_read_log_path,
)
from sase.memory.cli_log import handle_memory_log_command
from sase.memory.read_log import (
    READ_LOG_SCHEMA_VERSION,
    MemoryReadEvent,
    append_memory_read_event,
)
from sase.main.parser import create_parser

from .memory_handler_helpers import memory_read_event


def _log_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    events: Iterable[MemoryReadEvent],
    *argv: str,
) -> str:
    """Seed the current project's log and return the rendered ``memory log``."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    for event in events:
        append_memory_read_event(replace(event, project=tmp_path.name))
    return _render(*argv)


def _render(*argv: str) -> str:
    output = StringIO()
    console = Console(file=output, force_terminal=False, color_system=None, width=180)
    handle_memory_log_command(
        create_parser().parse_args(["memory", "log", *argv]), console=console
    )
    return output.getvalue()


def test_memory_log_summary_renders_grouped_read_stats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = (
        memory_read_event(
            read_id="read-a",
            canonical_path="foo.md",
            agent_name="agent-a",
            timestamp="2026-05-23T12:00:00+00:00",
            reason="Need foo context",
        ),
        memory_read_event(
            read_id="read-b",
            canonical_path="foo.md",
            agent_name="agent-b",
            timestamp="2026-05-23T12:01:00+00:00",
            reason="Need updated foo context",
        ),
        memory_read_event(
            read_id="read-c",
            canonical_path="bar.md",
            agent_name="agent-a",
            timestamp="2026-05-23T12:02:00+00:00",
            reason="Need bar context",
        ),
    )
    text = _log_output(tmp_path, monkeypatch, events)
    assert "SASE Memory Read Log" in text
    assert "Read events" in text
    assert "3" in text
    assert "Memory Paths (2)" in text
    assert "foo.md" in text
    assert "bar.md" in text
    assert "agent-b" in text
    assert "Need updated foo context" in text


def test_memory_log_summary_renders_empty_state_for_unknown_filter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = _log_output(tmp_path, monkeypatch, (), "--path", "missing.md")
    assert "path=missing.md" in text
    assert "No memory read events match the current filters." in text


def test_memory_log_path_drilldown_renders_individual_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = (
        memory_read_event(
            read_id="read-a",
            canonical_path="foo.md",
            agent_name="agent-a",
            timestamp="2026-05-23T12:00:00+00:00",
            reason="Need foo context",
        ),
        memory_read_event(
            read_id="read-b",
            canonical_path="foo.md",
            agent_name="agent-b",
            timestamp="2026-05-23T12:01:00+00:00",
            reason="Need updated foo context",
        ),
    )
    text = _log_output(tmp_path, monkeypatch, events, "--path", "foo.md")
    assert "path=foo.md" in text
    assert "Memory Paths (1)" in text
    assert "Memory Read Events (2)" in text
    # Only the events table shows the older read, in the configured timezone.
    assert "2026-05-23 08:00:00" in text
    assert "read-a" in text
    assert "read-b" in text
    assert "agent-b" in text
    assert "Need updated foo context" in text


def test_memory_log_composed_filters_render_matching_agent_drilldown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = (
        memory_read_event(
            read_id="read-b",
            canonical_path="foo.md",
            agent_name="agent-b",
            timestamp="2026-05-23T12:01:00+00:00",
            reason="Need updated foo context",
        ),
    )
    text = _log_output(
        tmp_path, monkeypatch, events, "--path", "foo.md", "--agent", "agent-b"
    )
    assert "path=foo.md, agent=agent-b" in text
    assert "Memory Paths (1)" in text
    assert "Agents (1)" in text
    assert "Memory Read Events (1)" in text
    assert "read-b" in text
    assert "foo.md" in text
    assert "agent-b" in text


def test_memory_log_json_output_filters_and_summarizes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = tmp_path.name
    home = tmp_path / "home"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    append_memory_read_event(
        memory_read_event(
            read_id="read-a",
            canonical_path="foo.md",
            agent_name="agent-a",
            timestamp="2026-05-23T12:00:00+00:00",
            reason="First",
            project=project,
        )
    )
    append_memory_read_event(
        memory_read_event(
            read_id="read-b",
            canonical_path="foo.md",
            agent_name="agent-b",
            timestamp="2026-05-23T12:01:00+00:00",
            reason="Second",
            project=project,
        )
    )
    append_memory_read_event(
        memory_read_event(
            read_id="read-c",
            canonical_path="bar.md",
            agent_name="agent-b",
            timestamp="2026-05-23T12:02:00+00:00",
            reason="Third",
            project=project,
        )
    )
    args = create_parser().parse_args(
        [
            "memory",
            "log",
            "--path",
            "foo.md",
            "--agent",
            "agent-b",
            "--json",
        ]
    )

    handle_memory_log_command(args)

    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "filters": {"agent": "agent-b", "path": "foo.md"},
        "other_projects": [],
        "project": project,
        "summary": [
            {
                "canonical_path": "foo.md",
                "distinct_agent_count": 1,
                "foreign_read_count": 0,
                "foreign_readers": [],
                "last_agent": "agent-b",
                "last_read_at": "2026-05-23T12:01:00+00:00",
                "last_reader_project": project,
                "last_reason": "Second",
                "owner": project,
                "read_count": 1,
            }
        ],
        "total_agents": 1,
        "total_foreign_reads": 0,
        "total_memory_paths": 1,
        "total_other_project_reads": 0,
        "total_reads": 1,
    }


def test_memory_log_json_summary_fans_out_batch_targets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = tmp_path.name
    home = tmp_path / "home"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    append_memory_read_event(
        replace(
            memory_read_event(
                read_id="read-batch",
                canonical_path="a.md",
                agent_name="agent-a",
                timestamp="2026-05-23T12:00:00+00:00",
                reason="Need a batch",
                project=project,
            ),
            schema_version=READ_LOG_SCHEMA_VERSION,
            resolved_path="",
            kind="note",
            selectors=("a.md", "b.md", "web:strand"),
            resolved_targets=("a.md", "b.md", "web:strand"),
        )
    )

    handle_memory_log_command(create_parser().parse_args(["memory", "log", "--json"]))

    payload = json.loads(capsys.readouterr().out)
    assert payload["total_memory_paths"] == 3
    assert payload["total_reads"] == 1
    assert [row["canonical_path"] for row in payload["summary"]] == [
        "a.md",
        "b.md",
        "web:strand",
    ]
    assert all(row["read_count"] == 1 for row in payload["summary"])

    handle_memory_log_command(
        create_parser().parse_args(["memory", "log", "--path", "b.md", "--json"])
    )

    filtered = json.loads(capsys.readouterr().out)
    assert filtered["total_memory_paths"] == 1
    assert filtered["total_reads"] == 1
    assert filtered["summary"] == [
        {
            "canonical_path": "b.md",
            "distinct_agent_count": 1,
            "foreign_read_count": 0,
            "foreign_readers": [],
            "last_agent": "agent-a",
            "last_read_at": "2026-05-23T12:00:00+00:00",
            "last_reader_project": project,
            "last_reason": "Need a batch",
            "owner": project,
            "read_count": 1,
        }
    ]


def _seed_glossary_read_event(tmp_path: Path, *, project: str) -> None:
    event = GlossaryReadEvent(
        schema_version=1,
        id="glossary-read-a",
        timestamp="2026-05-23T12:00:00+00:00",
        project=project,
        cwd=str(tmp_path),
        agent_name="agent-a",
        agent_source="SASE_AGENT_NAME",
        artifacts_dir=None,
        reason="Need Stitch",
        terms=("Stitch",),
        related_terms=("Patch",),
        depth_limit=None,
        definition_bytes=0,
        source_path=None,
    )
    log_path = glossary_read_log_path(project)
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_path.write_text(
        json.dumps(
            {
                "schema_version": event.schema_version,
                "id": event.id,
                "timestamp": event.timestamp,
                "project": event.project,
                "cwd": event.cwd,
                "agent_name": event.agent_name,
                "agent_source": event.agent_source,
                "artifacts_dir": event.artifacts_dir,
                "reason": event.reason,
                "terms": list(event.terms),
                "related_terms": list(event.related_terms),
                "depth_limit": event.depth_limit,
                "definition_bytes": event.definition_bytes,
                "source_path": event.source_path,
            },
            sort_keys=True,
        )
        + "\n",
        encoding="utf-8",
    )


def test_memory_log_include_glossary_json_adds_glossary_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = tmp_path.name
    home = tmp_path / "home"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    _seed_glossary_read_event(tmp_path, project=project)
    args = create_parser().parse_args(
        ["memory", "log", "--include", "glossary", "--json"]
    )

    handle_memory_log_command(args)

    payload = json.loads(capsys.readouterr().out)
    assert payload["glossary_summary"] == {"total_events": 1, "total_terms": 1}
    (event,) = payload["glossary_events"]
    assert event["terms"] == ["Stitch"]
    assert event["related_terms"] == ["Patch"]


def test_memory_log_include_glossary_rich_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path.name
    home = tmp_path / "home"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    _seed_glossary_read_event(tmp_path, project=project)
    output = StringIO()
    console = Console(file=output, force_terminal=False, color_system=None, width=180)
    args = create_parser().parse_args(["memory", "log", "--include", "glossary"])

    handle_memory_log_command(args, console=console)

    text = output.getvalue()
    assert "Glossary Read Events (1)" in text
    assert "Stitch" in text


def test_memory_log_json_id_outputs_raw_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    project = tmp_path.name
    home = tmp_path / "home"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    event = memory_read_event(
        read_id="read-b",
        canonical_path="foo.md",
        agent_name="agent-b",
        timestamp="2026-05-23T12:01:00+00:00",
        reason="Need updated foo context",
        project=project,
    )
    append_memory_read_event(event)
    args = create_parser().parse_args(["memory", "log", "--id", "read-b", "--json"])

    handle_memory_log_command(args)

    payload = json.loads(capsys.readouterr().out)
    assert payload == {
        "agent_name": "agent-b",
        "agent_source": "SASE_AGENT_NAME",
        "artifacts_dir": None,
        "blob_oid": None,
        "byte_count": 123,
        "canonical_path": "foo.md",
        "cwd": "/tmp/demo",
        "depth": None,
        "frontmatter_stripped": True,
        "id": "read-b",
        "included_blob_oids": [],
        "included_targets": [],
        "kind": "note",
        "project": project,
        "reason": "Need updated foo context",
        "resolved_path": "/tmp/demo/memory/foo.md",
        "resolved_targets": [],
        "schema_version": 1,
        "scope_origin": [],
        "selectors": [],
        "timestamp": "2026-05-23T12:01:00+00:00",
    }


def test_memory_log_id_drilldown_renders_full_event(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    project = tmp_path.name
    home = tmp_path / "home"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    append_memory_read_event(
        memory_read_event(
            read_id="read-b",
            canonical_path="foo.md",
            agent_name="agent-b",
            timestamp="2026-05-23T12:01:00+00:00",
            reason="Need updated foo context",
            project=project,
        )
    )
    output = StringIO()
    console = Console(
        file=output,
        force_terminal=False,
        color_system=None,
        width=180,
    )
    args = create_parser().parse_args(["memory", "log", "--id", "read-b"])

    handle_memory_log_command(args, console=console)

    text = output.getvalue()
    assert "Memory Read Event read-b" in text
    assert "Timestamp" in text
    assert "2026-05-23 08:01:00" in text
    assert "Agent" in text
    assert "agent-b" in text
    assert "Agent source" in text
    assert "SASE_AGENT_NAME" in text
    assert "Reason" in text
    assert "Need updated foo context" in text
    assert "CWD" in text
    assert "/tmp/demo" in text
    assert "Memory path" in text
    assert "foo.md" in text
    assert "Resolved path" in text
    assert "/tmp/demo/memory/foo.md" in text
    assert "Artifacts dir" in text
    assert "none" in text


def test_memory_log_unknown_id_errors(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    home = tmp_path / "home"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    args = create_parser().parse_args(["memory", "log", "--id", "missing"])

    with pytest.raises(SystemExit) as exc:
        handle_memory_log_command(args)

    captured = capsys.readouterr()
    assert exc.value.code == 1
    assert captured.out == ""
    assert "unknown memory read id: missing" in captured.err


def _seed_cross_project_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fill the logs of ``bob`` and ``dev`` with reads in both directions."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    own = memory_read_event(
        read_id="bob-own",
        canonical_path="docs.md",
        agent_name="bob-agent",
        timestamp="2026-05-23T12:00:00+00:00",
        reason="Own read",
        project="bob",
    )
    for event in (
        own,
        replace(own, id="bob-away", reason="Away read", target_project="dev"),
        replace(
            own,
            id="bob-home",
            canonical_path="tailnet.md",
            reason="Home read",
            scope_origin=(("tailnet.md", "home"),),
        ),
        replace(
            own,
            id="dev-foreign",
            project="dev",
            agent_name="dev-agent",
            timestamp="2026-05-23T13:00:00+00:00",
            reason="Foreign read",
            target_project="bob",
            target_kind="project",
            target_root="/work/bob",
        ),
    ):
        append_memory_read_event(event)


def test_memory_log_project_shows_foreign_readers_and_reads_of_other_projects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_cross_project_reads(tmp_path, monkeypatch)

    text = _render("-p", "bob")

    assert "2 (1 from other projects)" in text
    paths, _, others = text.partition("Reads of other projects (2)")
    assert "Memory Paths (1)" in paths
    assert "+dev 1" in paths
    assert "+dev dev-agent" in paths
    assert "Away read" not in paths and "Home read" not in paths
    assert "+dev" in others and "Away read" in others
    assert "+home" in others and "tailnet.md" in others
    assert _render("-p", "+bob") == text


def test_memory_log_home_collects_home_notes_from_every_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_cross_project_reads(tmp_path, monkeypatch)

    text = _render("--project", "home")

    assert "Memory Paths (1)" in text
    assert "tailnet.md" in text and "+bob 1" in text
    assert "docs.md" not in text


@pytest.mark.parametrize("read_id", ["bob-own", "bob-away", "bob-home", "dev-foreign"])
def test_memory_log_id_finds_rows_of_either_table(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, read_id: str
) -> None:
    _seed_cross_project_reads(tmp_path, monkeypatch)
    text = _render("-p", "bob", "--id", read_id)
    assert f"Memory Read Event {read_id}" in text
    assert ("Memory of" in text) == (read_id in {"bob-away", "dev-foreign"})


def test_memory_log_agent_drilldown_marks_whose_memory_was_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed_cross_project_reads(tmp_path, monkeypatch)
    text = _render("-p", "bob", "--agent", "bob-agent")
    assert "Memory Read Events (3)" in text
    assert "+dev docs.md" in text
    assert "+home tailnet.md" in text
    assert "Read from" not in text


def test_memory_log_project_json_reports_both_directions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _seed_cross_project_reads(tmp_path, monkeypatch)
    _render("-p", "bob", "--json")
    payload = json.loads(capsys.readouterr().out)
    assert payload["project"] == "bob"
    assert payload["total_reads"] == 2
    assert payload["total_foreign_reads"] == 1
    assert payload["total_other_project_reads"] == 2
    (summary,) = payload["summary"]
    assert summary["foreign_readers"] == [{"project": "dev", "read_count": 1}]
    assert summary["last_reader_project"] == "dev"
    assert [(row["owner"], row["read_count"]) for row in payload["other_projects"]] == [
        ("dev", 1),
        ("home", 1),
    ]


def test_memory_log_project_accepts_a_repo_that_is_not_a_project(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    text = _log_output(
        tmp_path,
        monkeypatch,
        [
            replace(
                memory_read_event(
                    read_id="linked",
                    canonical_path="AGENTS.md",
                    agent_name="agent-a",
                    timestamp="2026-05-23T12:00:00+00:00",
                    reason="Need the core rules",
                ),
                target_project="some-core",
                target_kind="linked",
            )
        ],
        "-p",
        "some-core",
    )
    assert "Need the core rules" in text

    with pytest.raises(SystemExit) as exc:
        _render("-p", "some-cor")
    assert exc.value.code == 1
    assert "unknown project: some-cor" in capsys.readouterr().err
