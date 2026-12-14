"""Shared helpers for the split prompt-stack submit/cancel tests.

The tests formerly lived in a single ``test_prompt_stack_submit_cancel``
module. Helpers shared by more than one split module live here under public
names; the ``test_prompt_stack_submit_*`` and
``test_prompt_stack_stash_cancel`` modules import only these public names
(never ``_``-prefixed names from each other).
"""

from __future__ import annotations

from textual.pilot import Pilot

from sase.ace.testing.wait import wait_for
from sase.ace.tui.modals.prompt_submit_choice_modal import PromptSubmitChoiceModal

__all__ = [
    "submit_choice_rows",
    "wait_for_submit_counts",
]


def submit_choice_rows(modal: PromptSubmitChoiceModal) -> list[str]:
    return [
        str(row.render())
        for row in modal.query(".prompt-submit-choice-row")
        if hasattr(row, "render")
    ]


async def wait_for_submit_counts(pilot: Pilot) -> None:
    """Wait until the open chooser has counted every launch row."""
    modal = pilot.app.screen
    assert isinstance(modal, PromptSubmitChoiceModal)
    await wait_for(pilot, lambda: not modal._uncounted)
