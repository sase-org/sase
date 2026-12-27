"""Every registered gate kind must choose what its ``y`` key copies."""

from __future__ import annotations

import pytest
from textual.screen import ModalScreen

from sase.ace.tui.modals import (
    CustomGateModal,
    LaunchApprovalModal,
    PlanApprovalModal,
    SudoRequestModal,
    UserQuestionModal,
    WorkflowHITLModal,
)
from sase.notification_gates.registry import adapter_for_kind, registered_gate_kinds

_PANEL = "open_copy_panel"

# A new gate kind fails the first test below until someone adds it here and so
# decides which modal reviews it and what ``y`` does there.
_COPY_KEYS: dict[str, tuple[type[ModalScreen], dict[str, str]]] = {
    "custom": (CustomGateModal, {"y": _PANEL}),
    "task_triage": (CustomGateModal, {"y": _PANEL}),
    "bead_snooze": (CustomGateModal, {"y": _PANEL}),
    "flag_triage": (CustomGateModal, {"y": _PANEL}),
    "bead_stale_cleanup": (CustomGateModal, {"y": _PANEL}),
    "plugins_required": (CustomGateModal, {"y": _PANEL}),
    "sudo": (SudoRequestModal, {"y": _PANEL}),
    "launch": (LaunchApprovalModal, {"y": "copy_preview"}),
    "hitl": (WorkflowHITLModal, {"y": "copy_output"}),
    "plan": (PlanApprovalModal, {"y": "copy_plan_path", "Y": "copy_plan"}),
    "epic_plan": (PlanApprovalModal, {"y": "copy_plan_path", "Y": "copy_plan"}),
    "question": (UserQuestionModal, {"y": _PANEL}),
}


def test_every_registered_gate_kind_has_a_copy_choice() -> None:
    assert set(_COPY_KEYS) == set(registered_gate_kinds())


@pytest.mark.parametrize("kind", sorted(_COPY_KEYS))
def test_gate_kind_binds_its_copy_keys(kind: str) -> None:
    modal_type, keys = _COPY_KEYS[kind]
    bindings = modal_type._merged_bindings
    assert bindings is not None
    for key, action in keys.items():
        assert [item.action for item in bindings.key_to_bindings[key]] == [action]
        assert callable(getattr(modal_type, f"action_{action}"))


def test_the_shared_modal_reviews_every_generic_form_but_sudo() -> None:
    # The dispatcher sends a sudo request to its own modal before it looks at
    # ``generic_form``, so sudo is the one generic kind with another panel.
    generic = {
        kind for kind in registered_gate_kinds() if adapter_for_kind(kind).generic_form
    }
    shared = {kind for kind, row in _COPY_KEYS.items() if row[0] is CustomGateModal}
    assert shared == generic - {"sudo"}


@pytest.mark.parametrize("modal_type", [CustomGateModal, SudoRequestModal])
def test_gate_panels_open_from_a_priority_key(modal_type: type[ModalScreen]) -> None:
    bindings = modal_type._merged_bindings
    assert bindings is not None
    assert all(item.priority for item in bindings.key_to_bindings["y"])
