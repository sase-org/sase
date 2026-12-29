"""Shared wording and answers for terminal and TUI restart questions."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence

from sase.reboot.operation_models import Choice, Question, Topic

GROUP_LABELS = {
    "pause": "working",
    "finish_first": "finishing",
    "keep_place": "waiting",
    "hand_over": "command handover",
    "approval": "approval",
    "unchanged": "unchanged",
    "stay_stopped": "stays stopped",
    "needs_user": "needs you afterwards",
    "unsaved": "not saved",
}


_RESUME_LABELS = {
    "back": "continued",
    "starting": "starting",
    "deferred": "waiting",
    "not_started": "waiting",
    "left": "refused",
    "failed": "failed",
}


def format_resume_outcomes(outcomes: Sequence[tuple[str, str | None]]) -> str:
    """Sum up one bulk request, from the outcome and the note of each agent."""
    counts = Counter(_RESUME_LABELS[outcome] for outcome, _ in outcomes)
    parts = []
    for label in dict.fromkeys(_RESUME_LABELS.values()):
        if not counts[label]:
            continue
        part = f"{counts[label]} {label}"
        if label == "waiting":
            reasons = dict.fromkeys(
                note
                for outcome, note in outcomes
                if note and _RESUME_LABELS[outcome] == label
            )
            if reasons:
                part += f" ({'; '.join(reasons)})"
        parts.append(part)
    return " · ".join(parts) or "No paused agent can be continued now."


def format_remaining(seconds: float | None) -> str:
    if seconds is None or not math.isfinite(seconds) or seconds <= 0:
        return "0s"
    whole = math.ceil(seconds)
    hours, rem = divmod(whole, 3600)
    minutes, secs = divmod(rem, 60)
    if hours:
        return f"{hours}h {minutes}m" if minutes else f"{hours}h"
    if minutes:
        return f"{minutes}m {secs}s" if secs else f"{minutes}m"
    return f"{secs}s"


def format_question_body(question: Question) -> str:
    count = len(question.rows)
    headers = {
        Topic.FINISHERS: f"Still finishing ({count}):",
        Topic.RISKS: f"New work that needs you afterwards ({count}):",
        Topic.FAILURES: f"Stopped, but work could not be saved ({count}):",
        Topic.CHURN: f"Working agents still active after pausing ({count}):",
    }
    lines = [headers[question.topic]]
    lines.extend(f"  {row.name} — {row.text}" for row in question.rows)
    return "\n".join(lines) + "\n"


def question_labels(question: Question) -> list[str]:
    labels: dict[tuple[Topic, Choice], str] = {
        (Topic.FINISHERS, Choice.RETRY): "[r] wait longer",
        (Topic.FINISHERS, Choice.PROCEED): "[p] proceed and review afterwards",
        (Topic.FINISHERS, Choice.CANCEL): "[C] cancel",
        (Topic.RISKS, Choice.PROCEED): "[p] proceed anyway",
        (Topic.RISKS, Choice.CANCEL): "[C] cancel",
        (Topic.FAILURES, Choice.RETRY): "[r] retry save",
        (
            Topic.FAILURES,
            Choice.PROCEED,
        ): "[p] proceed and review held workspaces afterwards",
        (Topic.FAILURES, Choice.CANCEL): "[C] cancel",
        (Topic.CHURN, Choice.RETRY): "[r] try again",
        (Topic.CHURN, Choice.CANCEL): "[C] cancel",
    }
    return [labels[(question.topic, choice)] for choice in question.choices]


def question_choice_map(question: Question) -> dict[str, Choice]:
    mapping: dict[str, Choice] = {}
    if Choice.RETRY in question.choices:
        mapping["r"] = Choice.RETRY
        mapping["retry"] = Choice.RETRY
        if question.topic is Topic.FINISHERS:
            mapping["w"] = Choice.RETRY
            mapping["wait"] = Choice.RETRY
    if Choice.PROCEED in question.choices:
        mapping["p"] = Choice.PROCEED
        mapping["proceed"] = Choice.PROCEED
    if Choice.CANCEL in question.choices:
        mapping["c"] = Choice.CANCEL
        mapping["cancel"] = Choice.CANCEL
    return mapping
