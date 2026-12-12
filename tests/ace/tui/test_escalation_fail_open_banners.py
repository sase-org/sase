"""Fail-open gate cards show the escalation-unavailable banner."""

from __future__ import annotations

from sase.ace.tui.modals.plan_approval_modal import PlanApprovalModal
from sase.ace.tui.modals.user_question_modal import UserQuestionModal


def test_question_modal_title_includes_fail_open_banner() -> None:
    modal = UserQuestionModal(
        [{"question": "Ship it?", "options": [{"label": "Yes"}]}],
        escalation_unavailable="escalation unavailable: no candidate",
    )
    markup = modal._title_markup()
    assert "User Questions" in markup
    assert "escalation unavailable: no candidate" in markup
    assert "[bold #FFAF00]" in markup


def test_question_modal_omits_banner_when_absent() -> None:
    modal = UserQuestionModal(
        [{"question": "Ship it?", "options": [{"label": "Yes"}]}],
    )
    assert modal._title_markup() == "[bold cyan]User Questions[/bold cyan]"


def test_plan_modal_title_includes_fail_open_banner() -> None:
    modal = PlanApprovalModal(
        "/tmp/plan.md",
        plan_content="# Plan",
        escalation_unavailable="escalation unavailable: pipe chain is full",
    )
    markup = modal._build_title_markup()
    assert "Plan Review" in markup
    assert "escalation unavailable: pipe chain is full" in markup
    assert "[bold #FFAF00]" in markup
