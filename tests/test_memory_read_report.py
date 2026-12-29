"""Tests for deferred modern memory-read Markdown reports."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from sase.agent.identity import AgentIdentity
from sase.memory.cli_read import build_memory_read_event_for_view
from sase.memory.memory_read_report import (
    MemoryReadReportSpec,
    _build_memory_read_report,
    memory_read_file_paths,
    memory_read_report_path,
    write_memory_read_report,
)
from sase.memory.read_log import (
    READ_LOG_SCHEMA_VERSION,
    MemoryReadEvent,
    append_memory_read_event,
    memory_read_log_path,
    read_memory_read_events,
)
from sase.memory.selector import resolve_memory_selector_batch
from sase.memory.selector_render import memory_selector_batch_markdown


def _write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _descriptor(
    *, link_reference: str | None = None, closure: str | None = None
) -> str:
    extra = ""
    if closure is not None:
        extra += f"closure: {closure}\n"
    elif link_reference is not None:
        extra += f"link_reference: {link_reference}\n"
    return (
        f"---\ntype: core\nweb: true\nroster: inline\n{extra}---\n\nDecision records.\n"
    )


def _note(body: str = "# Note\n") -> str:
    return "---\ntype: reference\nparent: AGENTS.md\n---\n" + body


def _strand(*, summary: str, body: str, keyword: str | None = None) -> str:
    keyword_line = "" if keyword is None else f"keyword: {keyword}\n"
    return f"---\n{keyword_line}summary: {summary}\n---\n{body}"


def _seed_decisions_web(
    root: Path, *, link_reference: str | None = None, closure: str | None = None
) -> None:
    _write(
        root / "sase" / "memory" / "decisions.md",
        _descriptor(link_reference=link_reference, closure=closure),
    )
    _write(
        root / "sase" / "memory" / "decisions" / "corpus-before-mechanism.md",
        _strand(
            keyword="Corpus Before Mechanism",
            summary="Corpus first.",
            body="Choose the corpus before building the retrieval mechanism.\n",
        ),
    )
    _write(
        root / "sase" / "memory" / "decisions" / "memory-webs.md",
        _strand(
            keyword="Memory Webs",
            summary="Flat descriptor plus strands.",
            body="A memory web keeps strands out of the descriptor.\n",
        ),
    )


def _event(
    *,
    cwd: Path,
    selectors: tuple[str, ...] = ("decisions:corpus-before-mechanism",),
    canonical_path: str = "decisions:corpus-before-mechanism",
    resolved_targets: tuple[str, ...] = ("decisions:corpus-before-mechanism",),
    included_targets: tuple[str, ...] = (),
    kind: str = "strand",
    depth: int | None = None,
    read_id: str = "read-modern",
) -> MemoryReadEvent:
    return MemoryReadEvent(
        schema_version=READ_LOG_SCHEMA_VERSION,
        id=read_id,
        timestamp="2026-08-01T12:00:00+00:00",
        project="demo-memory-report",
        cwd=str(cwd),
        canonical_path=canonical_path,
        resolved_path="",
        agent_name="agent-a",
        agent_source="SASE_AGENT_NAME",
        artifacts_dir="/tmp/artifacts",
        reason="needed the decision context",
        byte_count=128,
        frontmatter_stripped=False,
        kind=kind,  # type: ignore[arg-type]
        selectors=selectors,
        resolved_targets=resolved_targets,
        included_targets=included_targets,
        depth=depth,
        scope_origin=tuple((target, "project") for target in resolved_targets),
    )


def _spec(
    event: MemoryReadEvent | None = None,
    *,
    cwd: Path | None = None,
    report_path: str = "/tmp/memory-report.md",
) -> MemoryReadReportSpec:
    return MemoryReadReportSpec(
        event=event or _event(cwd=cwd or Path("/tmp/project")),
        agent_label=None,
        report_path=report_path,
    )


def test_report_path_is_deterministic_and_project_state_scoped(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    event = _event(cwd=tmp_path)

    first = memory_read_report_path(event)
    second = memory_read_report_path(event)

    assert first == second
    assert Path(first).parent == tmp_path / ".sase" / "memory_read_reports"


def test_build_report_uses_memory_show_command_and_current_markdown_output(
    tmp_path: Path,
) -> None:
    _seed_decisions_web(tmp_path, link_reference="none")
    event = _event(cwd=tmp_path, depth=0)

    report = _build_memory_read_report(_spec(event))

    assert (
        "sase memory show -p demo-memory-report "
        "decisions:corpus-before-mechanism -d 0 --format markdown"
    ) in report
    expected = memory_selector_batch_markdown(
        resolve_memory_selector_batch(
            ["decisions:corpus-before-mechanism"],
            depth=0,
            project_root=tmp_path,
            home_root=tmp_path / "home",
        )
    ).strip()
    assert "## Output" in report
    assert report.partition("## Output")[2].strip() == expected


def test_build_report_renders_bare_web_multi_target_output(tmp_path: Path) -> None:
    _seed_decisions_web(tmp_path, link_reference="none")
    event = _event(
        cwd=tmp_path,
        selectors=("decisions",),
        canonical_path="decisions:corpus-before-mechanism",
        resolved_targets=(
            "decisions:corpus-before-mechanism",
            "decisions:memory-webs",
        ),
        kind="web",
    )

    report = _build_memory_read_report(_spec(event))

    assert (
        "sase memory show -p demo-memory-report decisions -a --format markdown"
        in report
    )
    assert "---------- MEMORY WEB: decisions" in report
    assert "# Corpus Before Mechanism" in report
    assert "# Memory Webs" in report


def test_build_report_records_resolution_failure(tmp_path: Path) -> None:
    _seed_decisions_web(tmp_path)
    event = _event(
        cwd=tmp_path,
        selectors=("decisions:missing",),
        canonical_path="decisions:missing",
        resolved_targets=("decisions:missing",),
    )

    report = _build_memory_read_report(_spec(event))

    assert "## Note" in report
    assert "Could not re-resolve the memory selector batch:" in report
    assert "unknown memory strand" in report
    assert "Recorded selectors: decisions:missing" in report


def test_write_report_records_no_memory_read_event(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    _seed_decisions_web(tmp_path)
    view = resolve_memory_selector_batch(
        ["decisions:corpus-before-mechanism"],
        project_root=tmp_path,
        home_root=tmp_path / "home",
    )
    event = build_memory_read_event_for_view(
        view,
        reason="needed it",
        agent=AgentIdentity("agent-a", "test", None),
        cwd=tmp_path,
    )
    log_path = memory_read_log_path("demo-memory-report")
    append_memory_read_event(event, log_path=log_path)
    report_path = memory_read_report_path(event)

    assert (
        write_memory_read_report(_spec(event, report_path=report_path)) == report_path
    )

    assert read_memory_read_events(log_path=log_path) == (event,)


def test_write_report_uses_atomic_overwrite(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    _seed_decisions_web(tmp_path)
    calls: list[tuple[Path, bool, bytes]] = []

    def fake_atomic(path: Path, data: bytes, *, overwrite: bool) -> None:
        calls.append((path, overwrite, data))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)

    monkeypatch.setattr(
        "sase.memory.memory_read_report.write_bytes_atomically",
        fake_atomic,
    )
    event = _event(cwd=tmp_path)
    report_path = memory_read_report_path(event)

    assert (
        write_memory_read_report(_spec(event, report_path=report_path)) == report_path
    )

    assert calls
    assert calls[0][0] == Path(report_path)
    assert calls[0][1] is True
    assert b"## Output" in calls[0][2]


def test_write_report_prunes_old_reports(tmp_path: Path, monkeypatch: Any) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    _seed_decisions_web(tmp_path)
    event = _event(cwd=tmp_path)

    assert write_memory_read_report(
        _spec(event, report_path=memory_read_report_path(event))
    )

    for index in range(55):
        extra = replace(
            event,
            id=f"extra-{index}",
            timestamp=f"2026-08-01T12:{index:02d}:00+00:00",
        )
        extra_path = memory_read_report_path(extra)
        assert (
            write_memory_read_report(_spec(extra, report_path=extra_path)) == extra_path
        )

    report_dir = tmp_path / ".sase" / "memory_read_reports"
    assert len(list(report_dir.glob("*.md"))) == 50


def test_mixed_note_and_strand_report_uses_original_selector_batch(
    tmp_path: Path,
) -> None:
    _write(tmp_path / "sase" / "memory" / "tui_perf.md", _note("# Perf\n"))
    _seed_decisions_web(tmp_path, link_reference="none")
    event = _event(
        cwd=tmp_path,
        selectors=("decisions:corpus-before-mechanism", "tui_perf.md"),
        resolved_targets=("decisions:corpus-before-mechanism", "tui_perf.md"),
        kind="strand",
    )

    report = _build_memory_read_report(_spec(event))

    assert "decisions:corpus-before-mechanism tui_perf.md" in report
    output = report.partition("## Output")[2]
    note_header = "---------- MEMORY FILE: tui_perf.md"
    web_header = "---------- MEMORY WEB: decisions"
    assert f"\n{note_header}\n" in output
    assert f"\n{web_header}\n" in output
    assert output.index(note_header) < output.index("# Perf")
    assert output.index(web_header) < output.index(note_header)


def test_memory_read_file_paths_mixed_batch_in_printed_order(
    tmp_path: Path,
) -> None:
    _write(tmp_path / "sase" / "memory" / "tui_perf.md", _note("# Perf\n"))
    _seed_decisions_web(tmp_path, link_reference="none")
    event = _event(
        cwd=tmp_path,
        selectors=("decisions:corpus-before-mechanism", "tui_perf.md"),
        resolved_targets=("decisions:corpus-before-mechanism", "tui_perf.md"),
        kind="strand",
    )

    paths = memory_read_file_paths(event)

    assert len(paths) == 2
    assert paths[0] == str(
        tmp_path / "sase" / "memory" / "decisions" / "corpus-before-mechanism.md"
    )
    assert paths[1] == str(tmp_path / "sase" / "memory" / "tui_perf.md")
    assert all(Path(path).is_file() for path in paths)


def test_memory_read_file_paths_bare_web_returns_every_strand(
    tmp_path: Path,
) -> None:
    _seed_decisions_web(tmp_path, link_reference="none")
    event = _event(
        cwd=tmp_path,
        selectors=("decisions",),
        canonical_path="decisions:corpus-before-mechanism",
        resolved_targets=(
            "decisions:corpus-before-mechanism",
            "decisions:memory-webs",
        ),
        kind="web",
    )

    paths = memory_read_file_paths(event)

    assert paths == (
        str(tmp_path / "sase" / "memory" / "decisions" / "corpus-before-mechanism.md"),
        str(tmp_path / "sase" / "memory" / "decisions" / "memory-webs.md"),
    )
    assert str(tmp_path / "sase" / "memory" / "decisions.md") not in paths


def test_memory_read_file_paths_returns_only_requested_files(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path / "sase" / "memory" / "decisions.md",
        _descriptor(),
    )
    _write(
        tmp_path / "sase" / "memory" / "decisions" / "gates-never-block.md",
        _strand(
            keyword="A Gate Never Blocks",
            summary="Gate summary.",
            body="See ![[decisions/single-turn-agents]] for more.\n",
        ),
    )
    _write(
        tmp_path / "sase" / "memory" / "decisions" / "single-turn-agents.md",
        _strand(
            keyword="Agents Are Single-Turn",
            summary="Turn summary.",
            body="A run is one turn.\n",
        ),
    )
    event = _event(
        cwd=tmp_path,
        selectors=("decisions:gates-never-block",),
        canonical_path="decisions:gates-never-block",
        resolved_targets=("decisions:gates-never-block",),
    )

    paths = memory_read_file_paths(event)

    assert paths == (
        str(tmp_path / "sase" / "memory" / "decisions" / "gates-never-block.md"),
    )


def test_memory_read_file_paths_unresolvable_returns_empty(
    tmp_path: Path,
) -> None:
    _seed_decisions_web(tmp_path)
    event = _event(
        cwd=tmp_path,
        selectors=("decisions:missing",),
        canonical_path="decisions:missing",
        resolved_targets=("decisions:missing",),
    )

    assert memory_read_file_paths(event) == ()


def test_memory_read_file_paths_records_no_memory_read_event(
    tmp_path: Path, monkeypatch: Any
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    _seed_decisions_web(tmp_path)
    view = resolve_memory_selector_batch(
        ["decisions:corpus-before-mechanism"],
        project_root=tmp_path,
        home_root=tmp_path / "home",
    )
    event = build_memory_read_event_for_view(
        view,
        reason="needed it",
        agent=AgentIdentity("agent-a", "test", None),
        cwd=tmp_path,
    )
    log_path = memory_read_log_path("demo-memory-report")
    append_memory_read_event(event, log_path=log_path)

    assert memory_read_file_paths(event)

    assert read_memory_read_events(log_path=log_path) == (event,)


def test_build_report_lists_batch_versions_read(tmp_path: Path) -> None:
    import dataclasses

    _seed_decisions_web(tmp_path, link_reference="none")
    base = _event(cwd=tmp_path)
    event = dataclasses.replace(
        base,
        selectors=("decisions:corpus-before-mechanism", "decisions:memory-webs"),
        included_blob_oids=(
            ("decisions:corpus-before-mechanism", "a" * 40),
            ("decisions:memory-webs", "b" * 40),
        ),
    )

    report = _build_memory_read_report(_spec(event))

    assert "## Versions read" in report
    assert f"- **decisions:corpus-before-mechanism**: `blob:{'a' * 12}`" in report
    assert f"- **decisions:memory-webs**: `blob:{'b' * 12}`" in report


def test_build_report_lists_single_version_read(tmp_path: Path) -> None:
    import dataclasses

    _seed_decisions_web(tmp_path, link_reference="none")
    base = _event(cwd=tmp_path)
    event = dataclasses.replace(base, blob_oid="c" * 40)

    report = _build_memory_read_report(_spec(event))

    assert "## Versions read" in report
    assert f"`blob:{'c' * 12}`" in report


def test_build_report_omits_versions_section_without_targets(tmp_path: Path) -> None:
    import dataclasses

    _seed_decisions_web(tmp_path, link_reference="none")
    base = _event(cwd=tmp_path)
    event = dataclasses.replace(
        base,
        selectors=(),
        canonical_path="",
        resolved_targets=(),
    )

    report = _build_memory_read_report(_spec(event))

    assert "## Versions read" not in report


def _seed_note(root: Path, name: str, body: str) -> None:
    _write(root / "sase" / "memory" / name, _note(body))


def _docs_event(cwd: Path, **fields: Any) -> MemoryReadEvent:
    event = _event(
        cwd=cwd,
        selectors=("docs.md",),
        canonical_path="docs.md",
        resolved_targets=("docs.md",),
        kind="note",
    )
    return replace(event, scope_origin=(), **fields)


def test_foreign_report_shows_the_checkout_that_was_read(tmp_path: Path) -> None:
    reader, target = tmp_path / "dev", tmp_path / "bob"
    _seed_note(reader, "docs.md", "# Reader docs\n")
    _seed_note(target, "docs.md", "# Bob docs\n")
    event = _docs_event(
        reader,
        target_project="bob",
        target_kind="project",
        target_root=str(target),
    )

    report = _build_memory_read_report(_spec(event))

    assert "sase memory show -p bob docs.md --format markdown" in report
    assert "- **Memory of**: bob (project)" in report
    assert "# Bob docs" in report
    assert "# Reader docs" not in report
    assert memory_read_file_paths(event) == (
        str(target / "sase" / "memory" / "docs.md"),
    )


def test_foreign_report_never_falls_back_to_the_readers_note(tmp_path: Path) -> None:
    _seed_note(tmp_path, "docs.md", "# Reader docs\n")
    event = _docs_event(
        tmp_path, target_project="gone-project", target_root=str(tmp_path / "gone")
    )

    report = _build_memory_read_report(_spec(event))

    assert "# Reader docs" not in report
    assert "Could not re-resolve" in report


def test_home_note_report_replays_without_a_project(
    tmp_path: Path, monkeypatch: Any
) -> None:
    home, reader = tmp_path / "home", tmp_path / "dev"
    monkeypatch.setattr(Path, "home", lambda: home)
    _seed_note(home, "docs.md", "# Home docs\n")
    _seed_note(reader, "docs.md", "# Reader docs\n")
    event = replace(_docs_event(reader), scope_origin=(("docs.md", "home"),))

    report = _build_memory_read_report(_spec(event))

    assert "sase memory show docs.md --format markdown" in report
    assert "# Home docs" in report
    assert "# Reader docs" not in report
