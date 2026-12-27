"""Promoted task-type sections on the Artifacts Beads pane and its modals."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Label, TextArea

from sase.ace.tui.actions._artifacts_beads_issue_actions import (
    ArtifactsBeadsIssueActionsMixin,
)
from sase.ace.tui.modals.bead_editor_modal import BeadEditorModal, BeadEditorResult
from sase.ace.tui.modals.bead_preview_render import bead_description_markdown
from sase.ace.tui.widgets.artifacts.beads_data_models import ProjectBead
from sase.ace.tui.widgets.artifacts.beads_detail import (
    bead_body_markdown,
    bead_preview_markdown,
)
from sase.bead.model import Issue, IssueType
from tests._task_type_section_helpers import (
    INSTRUCTIONS,
    install_section_task_type,
    section_issue,
)
from tests.ace.tui._artifacts_beads_filtering_test_helpers import matched_bead_records
from tests.ace.tui._artifacts_beads_helpers import snapshot

_SECTIONS = (
    "## Bob Task\n\nTask: bob.md#^cache-fix  \nType: FEATURE\n\nONLY_IN_TASK\n\n"
    "## Feedback\n\nAlso cover ONLY_IN_FEEDBACK."
)


@pytest.fixture(autouse=True)
def _section_type(monkeypatch: pytest.MonkeyPatch) -> None:
    install_section_task_type(monkeypatch)


def _bug(**overrides: Any) -> Issue:
    values: dict[str, Any] = {
        "id": "alpha-bug",
        "title": "Retry drops jobs",
        "issue_type": IssueType.TASK,
        "description": "Seen twice.",
        "task_type": "bug",
        "task_type_fields": {"location": "src/retry.py", "repro": "fails on retry"},
    }
    values.update(overrides)
    return Issue(**values)


def test_detail_and_copied_markdown_lead_with_the_sections() -> None:
    issue = section_issue()
    expected = f"{_SECTIONS}\n\n## Description\n\nNever edit vault files."

    assert bead_body_markdown(issue) == expected
    assert f"\n\n{expected}\n" in bead_preview_markdown(issue, None, project="alpha")


def test_every_markdown_surface_shows_the_headings_inside_a_section() -> None:
    issue = section_issue(
        task_type_fields={
            "bob_task": "Fix it\n\nThe Goal:\n- One cache\n\nwhat's next?:\n- Ship it"
        }
    )
    expected = (
        "## Bob Task\n\nFix it\n\n"
        "### The Goal\n\n- One cache\n\n"
        "### what's next?\n\n- Ship it"
    )
    actions = _IssueActions(issue)
    actions._beads_issue_create()
    [modal] = actions.screens

    assert bead_body_markdown(issue).startswith(f"{expected}\n\n## Description")
    assert expected in bead_preview_markdown(issue, None, project="alpha")
    assert bead_description_markdown(issue).startswith(f"{expected}\n\n## Description")
    assert modal._issue.body == expected


def test_detail_omits_an_empty_description_only_when_sections_exist() -> None:
    assert bead_body_markdown(section_issue(description="")) == _SECTIONS
    assert bead_body_markdown(Issue("alpha-1", "Plain")) == (
        "## Description\n\n_No description._"
    )


def test_preview_card_leads_with_the_sections() -> None:
    assert bead_description_markdown(section_issue()) == (
        f"{_SECTIONS}\n\n## Description\n\nNever edit vault files."
    )
    assert bead_description_markdown(section_issue(description="")) == _SECTIONS


def test_preview_card_puts_a_followable_section_after_the_quoted_ones() -> None:
    issue = section_issue(instructions=INSTRUCTIONS)

    assert bead_description_markdown(issue) == (
        f"{_SECTIONS}\n\n"
        "## Instructions\n\n"
        "From dev:  \n- Check the relevant tests first.\n\n"
        "From sase_bob:  \n- Explore the `sase` repo.\n\n"
        "## Description\n\nNever edit vault files."
    )


def test_preview_card_shows_the_typed_body_without_adding_a_heading() -> None:
    rendered = bead_description_markdown(_bug())

    assert rendered.startswith("Seen twice.\n\n---\n\n")
    assert "src/retry.py" in rendered
    assert "## Description" not in rendered
    assert bead_description_markdown(Issue("alpha-1", "Plain")) == ""
    assert (
        bead_description_markdown(Issue("alpha-1", "Plain", description=" Text. "))
        == "Text."
    )


@pytest.mark.parametrize(
    ("query", "matches"),
    [
        ("only_in_task", True),
        ("ONLY_IN_FEEDBACK", True),
        ("ONLY_IN_BLOCK", False),
        ("ONLY_IN_DIGEST", False),
    ],
)
def test_filter_matches_the_typed_values_bead_search_matches(
    tmp_path: Path, query: str, matches: bool
) -> None:
    value = replace(snapshot(tmp_path), tasks=(ProjectBead("alpha", section_issue()),))

    matched = [record.bead_id for record in matched_bead_records(value, query)]

    assert matched == (["alpha-bob"] if matches else [])


class _IssueActions(ArtifactsBeadsIssueActionsMixin):
    def __init__(self, issue: Issue) -> None:
        self.screens: list[Any] = []
        self._pane = SimpleNamespace(
            external_links_for_row=lambda row: (),
            external_project_cache=lambda project: SimpleNamespace(
                capabilities=SimpleNamespace(mutations=True)
            ),
        )
        self._row = SimpleNamespace(issue=issue, project="alpha")

    def _selected_bead(self) -> Any:
        return self._pane, self._row

    def push_screen(self, screen: Any, callback: Any) -> None:
        del callback
        self.screens.append(screen)


@pytest.mark.parametrize(
    ("issue", "body"),
    [(section_issue(), _SECTIONS), (_bug(), "Seen twice.")],
)
def test_create_issue_seeds_the_task_instead_of_worker_rules(
    issue: Issue, body: str
) -> None:
    actions = _IssueActions(issue)

    actions._beads_issue_create()

    [modal] = actions.screens
    assert modal._issue.body == body


class _ModalApp(App[None]):
    ENABLE_COMMAND_PALETTE = False

    def compose(self) -> ComposeResult:
        yield from ()


async def test_editor_shows_sections_read_only_and_never_reports_them_changed() -> None:
    issue = section_issue(
        task_type_fields={"bob_task": "Fix [bold]this[/bold]\nand that"}
    )
    dismissed: list[BeadEditorResult | None] = []

    async with _ModalApp().run_test(size=(100, 60)) as pilot:
        modal = BeadEditorModal(issue)
        pilot.app.push_screen(modal, callback=dismissed.append)
        await pilot.pause()

        [section] = modal.query(".bead-modal-section-value").results(Label)
        description = modal.query_one("#bead-editor-description", TextArea)
        labels = [str(label.render()) for label in modal.query(".bead-modal-label")]
        assert "Bob Task (immutable)" in labels
        assert labels.index("Bob Task (immutable)") < labels.index("Description")
        assert str(section.render()) == "Fix [bold]this[/bold]\nand that"
        assert section.region.y < description.region.y
        assert description.text == "Never edit vault files."

        modal.action_save()
        await pilot.pause()

    [result] = dismissed
    assert result is not None
    assert result.changed_fields(issue) == {}
