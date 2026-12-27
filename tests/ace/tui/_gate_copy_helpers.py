"""Shared fixtures for the gate copy panel tests and image."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

from sase.ace.tui.modals.custom_gate_modal import CustomGateModalData
from sase.ace.tui.modals.gate_copy_items import join_gate_notes
from sase.core.question_copy_facade import (
    QuestionCopyCandidate,
    QuestionCopyItem,
    detect_question_copy_candidates,
)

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
