"""Cross-project ownership in the Agents, Memory and Statistics views."""

from __future__ import annotations

from dataclasses import replace

import pytest
from rich.console import Console, RenderableType
from rich.text import Text

from sase.ace.tui.memory_project_chip import memory_project_chip
from sase.ace.tui.memory_reads import MemoryReadDisplayEvent
from sase.ace.tui.memory_panel_catalog import MemoryRailNode
from sase.ace.tui.modals.memory_pane_instructions import (
    InstructionSubject,
    build_instruction_card_meta,
)
from sase.ace.tui.modals.memory_panel_web_rendering import build_rail_node_card_meta
from sase.ace.tui.modals.statistics_pane_views import StatisticsViewsRenderingMixin
from sase.ace.tui.models.fold_state import FoldLevel
from sase.ace.tui.widgets.prompt_panel._agent_context import (
    append_agent_context_section,
)
from sase.ace.tui.widgets.prompt_panel._agent_memory_reads import (
    ResponsiveMemoryReadsSection,
)
from sase.ace.tui.widgets.prompt_panel._agent_memory_versions import MemoryVersionChip
from sase.memory.read_log import MemoryReadPathSummary, MemoryReaderCount
from sase.project_display_names import ProjectDisplaySnapshot
from sase.project_tags.catalog import ProjectTagCatalog, ProjectTagTarget
from sase.stats.loader import StatisticsViewData
from sase.stats.ranges import StatsRange
from sase.stats.views import build_statistics_views
from tests.ace.tui.modals.memory_panel_test_helpers import (
    memory_note,
    memory_web_with_mentioning_strands,
    scope_ref,
    scope_snapshot,
)
from tests.ace.tui.widgets._agent_memory_reads_helpers import (
    make_hint_state,
    make_memory_read_event,
)

_OWNER = "gh_team__server"
_READER = "gh_team__client"


@pytest.fixture(autouse=True)
def _catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    catalog = ProjectTagCatalog(
        targets=(
            ProjectTagTarget(_OWNER, "api", accent="#CA545A"),
            ProjectTagTarget(_READER, "dev", accent="#1485A1"),
        )
    )
    monkeypatch.setattr(
        "sase.ace.tui.memory_project_chip.peek_project_tag_catalog", lambda: catalog
    )


def _plain(renderable: RenderableType) -> str:
    console = Console(width=160, no_color=True, legacy_windows=False)
    with console.capture() as capture:
        console.print(renderable)
    return capture.get()


def test_chip_uses_catalog_and_retains_repo_marks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase._project_display_cache.load_project_display_snapshot",
        lambda *_: pytest.fail("chip loaded projects"),
    )
    chip = memory_project_chip(_OWNER)
    assert chip.plain == "+api"
    assert any(str(span.style) == "bold #CA545A" for span in chip.spans)
    assert memory_project_chip("backend", "linked").plain == "▣ backend"
    assert memory_project_chip("org/backend", "external").plain == "◆ org/backend"
    monkeypatch.setattr(
        "sase.ace.tui.memory_project_chip.peek_project_tag_catalog", lambda: None
    )
    assert _OWNER not in memory_project_chip(_OWNER).plain


@pytest.mark.parametrize("level", [None, FoldLevel.EXPANDED])
def test_lane_counts_owners_and_keeps_hints_on_resize(level: FoldLevel | None) -> None:
    local = make_memory_read_event(
        canonical_path="cli_rules.md", timestamp="2026-06-10T10:00:00Z"
    )
    foreign = replace(
        local,
        id="foreign",
        target_project=_OWNER,
        target_kind="project",
        resolved_path="",
        selectors=("cli_rules.md", "roster:decisions"),
        resolved_targets=("cli_rules.md", "roster:decisions"),
    )
    home = replace(local, id="home", scope_origin=(("cli_rules.md", "home"),))
    events = tuple(MemoryReadDisplayEvent(event) for event in (foreign, local, home))
    hints = make_hint_state()
    text = Text()
    ranges: dict[str, tuple[int, int]] = {}
    sections: list[ResponsiveMemoryReadsSection] = []
    append_agent_context_section(
        text,
        memory_reads=events,
        hint_state=hints,
        memory_version_chips={"foreign": MemoryVersionChip("≡ now", "dim")},
        fold_level=level,
        responsive_ranges=ranges,
        memory_section_out=sections,
    )
    assert "3 reads · 4 files · 1 other project" in text.plain
    assert _OWNER not in text.plain
    start, end = ranges["MEMORY"]
    assert text.plain[start:end] == sections[0].logical_text.plain
    assert "[1] +api  cli_rules.md, roster:decisions" in text.plain
    assert "[2] cli_rules.md" in text.plain and "[3] cli_rules.md" in text.plain
    narrow = sections[0].render(44).plain.splitlines()[0]
    assert "[1] +api  cli_rules.md" in narrow
    assert "…" in narrow and narrow.endswith("≡ now")
    assert len(narrow) <= 44
    assert hints.hint_counter == 4
    assert hints.memory_reports[hints.hint_mappings[1]].event == foreign


def test_web_and_instruction_cards_share_foreign_reader_details() -> None:
    summary = MemoryReadPathSummary(
        canonical_path="glossary.md",
        read_count=9,
        distinct_agent_count=3,
        last_read_at="2026-11-01T10:01:00Z",
        last_agent="alpha",
        last_reason="Check rules",
        owner=_OWNER,
        last_reader_project=_READER,
        foreign_read_count=4,
        foreign_readers=(MemoryReaderCount(_READER, 3), MemoryReaderCount("tools", 1)),
    )
    ref = scope_ref(_OWNER, "api")
    note = memory_note("glossary", note_type=None)
    web = memory_web_with_mentioning_strands()
    snapshot = scope_snapshot(
        ref, (note,), webs=(web,), read_summaries={"glossary.md": summary}
    )
    node = MemoryRailNode(note=note, depth=0, web=web)
    subject = InstructionSubject(
        "instructions:project:api/.",
        "AGENTS.md",
        "AGENTS.md",
        True,
        False,
        False,
        0,
        (),
    )
    for card in (
        build_rail_node_card_meta(snapshot, node, accent="blue"),
        build_instruction_card_meta(
            subject,
            accent="blue",
            read_summary=replace(summary, canonical_path="AGENTS.md"),
        ),
    ):
        plain = _plain(card)
        assert (
            "Reads" in plain and "9 · 4 from other projects (+dev 3, +tools 1)" in plain
        )
        assert "Last audited read" in plain and "+dev alpha · Check rules" in plain
        assert _READER not in plain
    local = replace(summary, last_reader_project=_OWNER)
    assert "+api alpha" not in _plain(
        build_instruction_card_meta(subject, accent="blue", read_summary=local)
    )


def test_statistics_names_all_owners_except_the_selected_project() -> None:
    views = build_statistics_views(
        {},
        {
            "memories": [
                {"name": "same.md", "count": 3, "distinct_agents": 2, "owner": _OWNER},
                {"name": "same.md", "count": 1, "distinct_agents": 1, "owner": _READER},
                {"name": "old.md", "count": 1, "distinct_agents": 1},
            ]
        },
    )
    result = StatisticsViewData(
        view="activity",
        selected_range=StatsRange(0, 60, "minute", "test"),
        generated_at=60,
        views=views,
        project_display_snapshot=ProjectDisplaySnapshot(
            {_OWNER: "api", _READER: "dev"}
        ),
    )
    render = StatisticsViewsRenderingMixin()._activity_renderable
    all_projects = _plain(render(views.activity, result))
    assert "+api same.md" in all_projects and "+dev same.md" in all_projects
    assert "old.md" in all_projects and _OWNER not in all_projects
    single = _plain(render(views.activity, replace(result, project_filter=_OWNER)))
    assert (
        single.count("same.md") == 2
        and "+api" not in single
        and "+dev same.md" in single
    )
