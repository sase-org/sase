"""Tests for the shared plan-approval choice registry."""

from __future__ import annotations

from pathlib import Path

from sase.plan_approval_choices import (
    PLAN_APPROVAL_AUTO_MODE_CHOICES,
    PLAN_APPROVAL_CHOICE_IDS,
    PLAN_APPROVAL_CLI_KINDS,
    PLAN_APPROVAL_MODAL_CHOICES,
    PlanApprovalProtocolFields,
    approval_protocol_for_choice,
    custom_modal_choice_for_key,
    plan_approval_protocol_for_selection,
    plan_approval_response_message_for_selection,
    plan_approval_selection_for_choice,
    require_plan_approval_choice,
)


def test_registry_exposes_existing_local_surface_vocabularies() -> None:
    assert PLAN_APPROVAL_MODAL_CHOICES == ("approve", "tale", "epic", "legend")
    assert PLAN_APPROVAL_CLI_KINDS == (
        "approve",
        "commit",
        "epic",
        "legend",
        "tale",
    )
    assert PLAN_APPROVAL_AUTO_MODE_CHOICES == ("approve", "tale", "epic")

    assert PLAN_APPROVAL_CHOICE_IDS == ("approve", "commit", "reject", "feedback")

    assert custom_modal_choice_for_key("a") == "approve"
    assert custom_modal_choice_for_key("t") == "tale"
    assert custom_modal_choice_for_key("e") == "epic"
    assert custom_modal_choice_for_key("l") == "legend"


def test_wait_option_is_allowed_on_coder_and_epic_choices() -> None:
    assert require_plan_approval_choice("approve").allow_wait_option is True
    assert require_plan_approval_choice("tale").allow_wait_option is True
    assert require_plan_approval_choice("epic").allow_wait_option is True
    assert require_plan_approval_choice("legend").allow_wait_option is True
    assert require_plan_approval_choice("run").allow_wait_option is True
    assert require_plan_approval_choice("commit").allow_wait_option is False
    assert require_plan_approval_choice("reject").allow_wait_option is False


def test_run_choice_is_first_class_no_commit_approval() -> None:
    record = require_plan_approval_choice("run")

    assert approval_protocol_for_choice("run") == PlanApprovalProtocolFields(
        action="approve",
        commit_plan=False,
        run_coder=True,
    )
    assert record.archive_side_effect is True
    assert record.persist_action == "approve"
    assert record.response_message == "Running coder"
    assert record.cli_kind_name is None


def test_epic_choice_delegates_archive_and_launch_to_monitor() -> None:
    record = require_plan_approval_choice("epic")

    assert record.archive_side_effect is False
    assert "`sase monitor`" in record.consequence_text
    assert "`sase monitor list`" in record.consequence_text
    assert "planner's agent-session row" in record.consequence_text


def test_legend_choice_is_human_only_and_delegates_launch() -> None:
    record = require_plan_approval_choice("legend")

    assert record.display_label == "Legend"
    assert record.response_message == "Legend approved"
    assert record.protocol == PlanApprovalProtocolFields("legend", True, True)
    assert record.custom_modal_key == "l"
    assert record.review_modal_key == "L"
    assert record.cli_kind_name == "legend"
    assert record.auto_mode_eligible is False
    assert record.persist_action == "legend"
    assert record.archive_side_effect is False
    assert "`sase monitor`" in record.consequence_text


def test_selected_option_sets_drive_protocol_fields() -> None:
    assert plan_approval_selection_for_choice("approve", tier="tale") == (
        "approve",
        "commit",
    )
    assert plan_approval_selection_for_choice(
        "approve", tier="tale", commit_plan=False, run_coder=True
    ) == ("approve",)
    assert plan_approval_protocol_for_selection(
        ("commit",), tier="tale"
    ) == PlanApprovalProtocolFields("approve", True, False)
    assert plan_approval_protocol_for_selection(
        ("approve",), tier="epic"
    ) == PlanApprovalProtocolFields("epic", True, True)
    assert plan_approval_selection_for_choice("approve", tier="legend") == ("approve",)
    assert plan_approval_protocol_for_selection(
        ("approve",), tier="legend"
    ) == PlanApprovalProtocolFields("legend", True, True)
    assert (
        plan_approval_response_message_for_selection(("approve",), tier="legend")
        == "Legend approved"
    )


def test_retired_choice_tables_stay_removed() -> None:
    root = Path(__file__).resolve().parents[1]
    source_files = [
        root / "src/sase/ace/tui/modals/plan_approval_modal.py",
        root / "src/sase/ace/tui/modals/approve_options_modal.py",
        root / "src/sase/ace/tui/modals/_approve_options_format.py",
        root / "src/sase/ace/tui/modals/_approve_options_inputs.py",
    ]
    retired_names = {
        "_PLAN_APPROVAL_CHOICE_PROTOCOL",
        "_CHOICE_KEYS",
        "_CHOICE_LABELS",
        "_CHOICE_CONSEQUENCES",
    }

    for source_file in source_files:
        text = source_file.read_text(encoding="utf-8")
        for retired_name in retired_names:
            assert retired_name not in text
