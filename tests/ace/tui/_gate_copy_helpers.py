"""Shared fixtures for the gate notes and copy tests and images."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from textual.pilot import Pilot

from sase.ace.testing import wait_for
from sase.ace.tui.keymaps import GateModalKeymaps
from sase.ace.tui.modals.custom_gate_modal import (
    CustomGateModal,
    CustomGateModalData,
    CustomGateModalResult,
)
from sase.ace.tui.modals.gate_copy_items import join_gate_notes
from sase.core.question_copy_facade import (
    QuestionCopyCandidate,
    QuestionCopyItem,
    detect_question_copy_candidates,
)

from sase.notification_gates.presentation import GateChip

from ._custom_gate_modal_helpers import data, option

#: The command circled in the screenshot that asked for this feature.
MAC_GATE_COMMAND = (
    "sase run '%m:@xlarge What is using the most memory on this Mac? Only read: "
    "use ps and vm_stat, change nothing, and answer in five lines.'"
)

#: That gate's notes, exactly as its author wrote them for reading, not copying.
MAC_GATE_NOTES = (
    "This takes a few minutes at the Mac. Nothing there has been changed yet.",
    "1. In a terminal on the Mac, run `claude auth status`. If it says you are not "
    "signed in, run `claude auth login`. This can't be checked over SSH, because SSH "
    "can't read your Keychain.",
    "2. Open Activity Monitor on its Memory tab.",
    "3. In the same terminal, start one small read-only agent on the model Bob tasks "
    f"use:\n`{MAC_GATE_COMMAND}`",
    "4. Keep using the Mac while it runs. Watch the memory pressure graph, and see the "
    "agent in `sase tui` or `sase agent list -a`. It should finish as DONE and say "
    "claude, not another provider.",
)


#: The two values that gate's author could have declared, in paste order.
MAC_GATE_SNIPPETS = (
    QuestionCopyItem("claude auth status", "Check sign-in"),
    QuestionCopyItem(MAC_GATE_COMMAND, "Start the agent"),
)


_RELEASE_REPO = "https://github.com/sase-org/sase"
RELEASE_REHEARSAL_URL = f"{_RELEASE_REPO}/actions/runs/52368636033"
RELEASE_PUBLISHER_URL = "https://pypi.org/manage/project/sase/settings/publishing/"
RELEASE_COMMIT = "777a4833fd7f0c1e5b2d94a86e3fb07c1d52a9e4"

#: A release gate as agents wrote them before the skill taught any layout: six
#: paragraphs with their values buried in the prose.
RELEASE_PROSE_NOTES = (
    "Approving tags v0.20.0, publishes sase 0.20.0 to PyPI, and cannot be undone. "
    "PyPI never accepts the same version twice, so a bad build needs a new version.",
    f"Candidate: branch `release/v0.20.0-2` at commit {RELEASE_COMMIT}. It contains "
    "every change that landed before the branch was cut, plus the changelog.",
    "Commits left out: two documentation fixes that landed after the cut. They ship "
    "with the next release and change nothing that users install.",
    f"Green rehearsal: {RELEASE_REHEARSAL_URL} built the wheel and the sdist, checked "
    "their identity, and installed both on Ubuntu and macOS without publishing.",
    "Before approving, confirm that the trusted publisher is still configured at "
    f"{RELEASE_PUBLISHER_URL} because the upload fails without it.",
    "Retries: approval also covers rerunning failed jobs at the same tag, so a flaky "
    "test needs no second approval.",
)

#: The same decision written with the conventions the skill teaches now.
RELEASE_STRUCTURED_NOTES = (
    "Approving tags v0.20.0, publishes sase 0.20.0 to PyPI, and cannot be undone.",
    "Branch: release/v0.20.0-2\n"
    "Commit: 777a4833fd7f\n"
    f"Rehearsal: {RELEASE_REHEARSAL_URL}",
    "Checks that passed:\n"
    "- Identity, build, and verify-only publish\n"
    "- Install on Ubuntu and macOS, from both the wheel and the sdist",
    "Retries: approval also covers rerunning failed jobs at the same tag, so a flaky "
    "test needs no second approval.",
)

RELEASE_SNIPPETS = (
    QuestionCopyItem(RELEASE_PUBLISHER_URL, "PyPI trusted publisher"),
    QuestionCopyItem(RELEASE_REHEARSAL_URL, "Green rehearsal run"),
)


def record_clipboard(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Collect clipboard writes instead of touching the host clipboard."""
    copied: list[str] = []
    monkeypatch.setattr(
        "sase.ace.tui.actions.clipboard._delivery.copy_to_system_clipboard",
        lambda content: copied.append(content) is None or True,
    )
    return copied


async def open_gate(
    pilot: Pilot[None],
    gate: CustomGateModalData,
    results: list[CustomGateModalResult | None] | None = None,
    *,
    gate_keymaps: GateModalKeymaps | None = None,
    copy_bundle_key: str | None = None,
) -> CustomGateModal:
    """Open *gate* and wait until its first decision has focus."""
    modal = CustomGateModal(
        gate, gate_keymaps=gate_keymaps, copy_bundle_key=copy_bundle_key
    )
    answers = [] if results is None else results
    pilot.app.push_screen(modal, answers.append)
    await wait_for(pilot, lambda: pilot.app.focused is not None)
    return modal


def release_gate_data(notes: tuple[str, ...], **overrides: Any) -> CustomGateModalData:
    """Return the release gate with *notes* and both of its declared links."""
    return with_found_values(
        data(
            options=(
                option("publish", label="Tag and publish", icon="🚀"),
                option("hold", label="Hold the release", icon="✋"),
            ),
            branches=(("publish",), ("hold",)),
            notes=notes,
            icon="🚀",
            sender="Release publish",
            gate_title="Tag v0.20.0 and publish sase 0.20.0 to PyPI?",
            chip=GateChip("📦", "sase 0.20.0", "#5FD75F"),
            origin_agent="sase-264.1.3",
            **overrides,
        ),
        RELEASE_SNIPPETS,
    )


def with_found_values(
    gate: CustomGateModalData, snippets: tuple[QuestionCopyItem, ...] = ()
) -> CustomGateModalData:
    """Return *gate* with the values the real loader would offer for it."""
    return replace(
        gate,
        copy_snippets=snippets,
        copy_candidates=found_in(gate.notes, snippets),
    )


def found_in(
    notes: tuple[str, ...], snippets: tuple[QuestionCopyItem, ...] = ()
) -> tuple[QuestionCopyCandidate, ...]:
    """Run the shipped detector over the notes as the gate shows them."""
    return detect_question_copy_candidates(
        join_gate_notes(notes), tuple(item.text for item in snippets)
    )


def mac_gate_data(
    snippets: tuple[QuestionCopyItem, ...] = (), **overrides: Any
) -> CustomGateModalData:
    """Return the screenshot gate: two singleton decisions and its real notes."""
    return with_found_values(
        data(
            options=(option("ready", icon="✅"), option("stop", icon="✋")),
            branches=(("ready",), ("stop",)),
            notes=MAC_GATE_NOTES,
            gate_title="Is the MacBook ready to run agents for @mac tasks?",
            **overrides,
        ),
        snippets,
    )
