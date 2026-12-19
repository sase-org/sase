"""Tests for the ACE help modal tab-scoped content."""

from __future__ import annotations

from rich.text import Text

from sase.ace.query_history import QueryHistoryStacks
from sase.ace.query_record import QueryRecord
from sase.ace.testing import AcePage
from sase.ace.tui import artifact_tabs
from sase.ace.tui.keymaps import load_keymap_registry
from sase.ace.tui.modals.help_modal import HelpModal
from sase.ace.tui.modals.help_modal.query_sections import add_saved_queries_section
from sase.feature_flags import override_flags


def test_help_modal_refresh_for_tab_rebuilds_sections() -> None:
    modal = HelpModal(
        current_tab="patches",
        active_query='"feature"',
        registry=load_keymap_registry({}),
        saved_queries={"1": '"feature"'},
    )

    left = modal._build_left_column().plain
    right = modal._build_right_column().plain
    combined = left + right
    assert "Artifact Views" in left
    assert "Commits Pane (stitches)" in left
    assert "Beads Pane" in left
    assert "Files Pane" not in combined
    assert "Filter kind, status, or tier" in combined
    assert "Filter project or creation date" in combined
    assert "Title/body/id/metadata (AND)" in combined
    assert "Patch Actions" in combined
    assert "Create bead" in combined
    assert "Close / reopen bead" in combined
    assert "Copy Mode · Beads" in combined
    assert "Copy Mode · Other" in combined
    assert "[01]" in left
    assert "01-9 / 00" in right
    assert "Choose saved Patch query" in right
    jump_keys = " / ".join(
        descriptor.digit_shortcut
        for descriptor in artifact_tabs.resolve_artifacts_subtabs()
        if descriptor.digit_shortcut is not None
    )
    assert (jump_keys or "1 / 2 / 3 / 4") in left
    assert "Jump to numbered artifact views" in left
    assert "Cycle top-level views" in left
    assert "Select first / last entry" in combined
    assert "Scroll right detail down / up" in combined
    assert "Move down / up 10 entries" in combined
    assert "Move down / up 5 entries" not in combined
    assert "Hint jump (' first / back)" in combined
    assert "Load more / unload one page" in combined
    assert "omitted/all unlimited" in combined
    assert "Pick (seeded); rewrite project:" in combined
    assert "Filter (seeds current)" in combined
    assert "Single; omitted seeds current" in combined
    assert "PR Navigation" in combined
    assert "Snippet action else list shift" in combined
    assert "Glossary panel" in combined
    assert "Memory Panel" in combined
    assert "gm / Ctrl+G m" in combined
    assert "Snippets Panel" in combined
    assert "gT / Ctrl+G T" in combined
    assert "Toggle Scope" in combined
    assert "Reload digest, keep draft" in combined
    assert "Review disk vs draft" in combined
    assert "Retry chezmoi apply" in combined
    # Loose balance guard: a better split point would move the right column's
    # first section and re-baseline the help keymap PNG goldens, so tolerate the
    # small drift that new right-column rows (e.g. General) add over time.
    # Hiding the Agent and beta Files sections trims the left column.
    # The Prompt Inputs Apply and g< fill rows each add one line of prompt help, and
    # so do the menu replace and add keys.
    assert abs(len(left.splitlines()) - len(right.splitlines())) <= 80

    modal.refresh_for_tab("agents", active_query=None)

    assert modal._current_tab == "agents"
    assert modal._active_query is None
    assert "Agents Tab" in modal._build_title().plain
    agents_left = modal._build_left_column().plain
    agents_right = modal._build_right_column().plain
    assert "Agent Actions" in agents_left
    assert "Jump numbered member/neighbor" in agents_left
    assert "Neighbors modal" not in agents_left
    assert "Cycle foldable section/member" in agents_right
    assert "Inherit MEMBERS then panel" in agents_right
    agents_combined = agents_left + agents_right
    assert "sase instructions" in agents_combined
    assert "Preview this project's bundle" in agents_combined
    assert "Print a named agent's bundle" in agents_combined
    assert "Diff one run against loads" in agents_combined
    assert "Handoff-aware miss report" in agents_combined
    assert "Ctrl+S in panel" in agents_combined
    assert "Apply values, don't launch" in agents_combined
    assert "g< / Ctrl+G <" in agents_combined
    assert "Fill placeholders, no launch" in agents_combined


async def test_help_digits_do_not_load_saved_queries(monkeypatch) -> None:
    async with AcePage(query='"feature"') as page:
        calls: list[str] = []
        monkeypatch.setattr(
            page.app,
            "action_load_saved_query_7",
            lambda: calls.append("7"),
        )
        page.app.push_screen(
            HelpModal(
                current_tab="patches",
                active_query=page.app.canonical_query_string,
                registry=page.app._keymap_registry,
                saved_queries={"7": '"other"'},
            )
        )
        await page.expect_modal("HelpModal")

        await page.press("7", "2")
        await page.pause()
        assert calls == []
        assert page.app.canonical_query_string == '"feature" limit:100'
        assert page.state["modal"] == "HelpModal"


def test_help_modal_agent_pane_section_follows_retired_flag() -> None:
    registry = load_keymap_registry({})
    columns: dict[bool, str] = {}
    artifact_tabs.reset_artifacts_subtabs_cache()
    try:
        for retired in (True, False):
            artifact_tabs.reset_artifacts_subtabs_cache()
            with override_flags(artifacts_agent_pane_retired=retired):
                modal = HelpModal(current_tab="patches", registry=registry)
                columns[retired] = (
                    modal._build_left_column().plain + modal._build_right_column().plain
                )
    finally:
        artifact_tabs.reset_artifacts_subtabs_cache()

    assert "Agent Pane" not in columns[True]
    assert "Agent Pane" in columns[False]


def test_help_modal_files_pane_section_follows_beta_flag() -> None:
    registry = load_keymap_registry({})
    columns: dict[bool, str] = {}
    artifact_tabs.reset_artifacts_subtabs_cache()
    try:
        for enabled in (False, True):
            artifact_tabs.reset_artifacts_subtabs_cache()
            with override_flags(artifacts_files_pane=enabled):
                modal = HelpModal(current_tab="patches", registry=registry)
                columns[enabled] = (
                    modal._build_left_column().plain + modal._build_right_column().plain
                )
    finally:
        artifact_tabs.reset_artifacts_subtabs_cache()

    assert "Files Pane" not in columns[False]
    assert "Files Pane" in columns[True]


def test_saved_query_help_badges_keep_fixed_box_width() -> None:
    text = Text()
    add_saved_queries_section(
        text,
        'STATUS="Ready"',
        queries={"1": 'STATUS="Ready"', "9": "X" * 100},
        saved_query_prefix="Ctrl+X",
    )

    lines = text.plain.splitlines()[1:]
    assert lines
    assert all(len(line) == 57 for line in lines)
    assert "[Ctrl+X1]" in text.plain


def test_help_modal_renders_active_non_patch_query_history() -> None:
    modal = HelpModal(
        current_tab="artifacts",
        active_query="status:open",
        registry=load_keymap_registry({}),
        pane_id="beads",
        query_history=QueryHistoryStacks(
            prev=[QueryRecord(source="status:closed", canonical="status:closed")],
            next=[QueryRecord(source="status:open", canonical="status:open")],
        ),
        query_history_enabled=True,
    )

    combined = modal._build_left_column().plain + modal._build_right_column().plain

    assert "Query History" in combined
    assert "status:closed" in combined
    assert "status:open" in combined


def test_help_modal_omits_query_history_when_contract_disabled() -> None:
    modal = HelpModal(
        current_tab="artifacts",
        active_query="status:open",
        registry=load_keymap_registry({}),
        pane_id="beads",
        query_history=QueryHistoryStacks(
            prev=[QueryRecord(source="status:closed", canonical="status:closed")],
            next=[],
        ),
        query_history_enabled=False,
    )

    combined = modal._build_left_column().plain + modal._build_right_column().plain

    assert "Query History" not in combined
    assert "status:closed" not in combined
