"""sase's TUI PNG visual snapshots for promoted task-type sections."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.modals.bead_editor_modal import BeadEditorModal
from sase.ace.tui.modals.bead_preview_modal import BeadPreviewModal
from sase.ace.tui.models.bead_preview import BeadPreview, BeadStoreRef
from sase.bead.model import Issue, PhaseSize
from tests._task_type_section_helpers import install_section_task_type, section_issue
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patch_startup_loaders,
    patches,
    wait_for_startup,
    wait_for_svg_contains,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual

_TASK = """\
Task: bob.md#^no-clean-chore-type-expand · in bob ‹ dev ‹ root
Type: CLEAN · Created: 2026-06-25

Remove the clean/chore type lead expansion configuration.

Requirements:

- Delete the snippet
  - and its tests
- Keep the feature and fix leads"""


def _sectioned_task() -> Issue:
    return section_issue(
        id="bob-cli-120",
        title="Remove clean/chore type lead expansion",
        description=(
            "This task lives in Bryan's Bob vault. Never edit vault files.\n\n"
            "Your task is this bead's Bob Task section."
        ),
        size=PhaseSize.LARGE,
        created_at="2026-06-25T12:00:00+00:00",
        updated_at="2026-07-06T10:00:00+00:00",
        task_type_fields={
            "bob_task": _TASK,
            "requested_changes": "Keep the docs lead too.",
        },
    )


async def test_bead_preview_sections_card_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch)
    install_section_task_type(monkeypatch)
    store = BeadStoreRef(
        project_key="bob-cli",
        project_label="bob-cli",
        beads_dir=Path("/tmp/beads"),
        primary_workspace=Path("/tmp"),
    )
    preview = BeadPreview(
        issue=_sectioned_task(),
        ancestors=(),
        children=(),
        depends_on=(),
        blocks=(),
        store=store,
        plan_reference=None,
        plan_source=None,
        plan_path=None,
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        page.app.push_screen(BeadPreviewModal(store, "bob-cli-120", preview=preview))
        await page.expect_modal("BeadPreviewModal")
        await wait_for_svg_contains(page, "Feedback")
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "bead_preview_card_sections_dark_120x40",
            title="ACE bead preview card - task with promoted sections",
        )


async def test_bead_editor_sections_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_startup_loaders(monkeypatch)
    install_section_task_type(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        page.app.push_screen(BeadEditorModal(_sectioned_task()))
        await page.expect_modal("BeadEditorModal")
        await wait_for_svg_contains(page, "Feedback")
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            "bead_editor_sections_dark_120x40",
            title="ACE bead editor - read-only sections above the description",
        )
