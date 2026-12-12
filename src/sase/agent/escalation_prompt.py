"""Successor prompt for a host-enforced escalation floor handoff."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from typing import Any

_CONSENT_BOUNDARY = (
    "Consent boundary: never grant yourself authority the user must give. "
    "That includes secrets, spending, destructive or protected overwrites, "
    "physical actions, scope changes, and preferences only Bryan holds. "
    "Re-ask those immediately with `sase questions`, which succeeds at the "
    "floor. Prefer plan Decisions over questions. Re-ask or re-propose only "
    "if the withheld boundary is still needed. Findings you make are not "
    "user answers."
)


def build_escalation_successor_prompt(
    *,
    trigger: str,
    to_rung: str,
    from_rung: str | None,
    questions: Sequence[Mapping[str, Any]] | None = None,
    extra_payload: Mapping[str, Any] | None = None,
    plan: Mapping[str, Any] | None = None,
) -> str:
    """Return the pipe prompt that takes over a below-floor human boundary."""
    withheld = _format_withheld_boundary(questions, extra_payload, plan)
    origin = from_rung or "unknown"
    lines = [
        f"You are the `{to_rung}` escalation successor for a `{trigger}` "
        "boundary withheld from a below-floor agent.",
        "",
        "Take over the work. Finish this episode, or hand routine remaining "
        "work back down with `sase pipe`. There is no automatic demotion.",
        "",
        f"The originating agent ranked `{origin}`. Bryan has not seen this boundary.",
        "",
    ]
    if plan is not None:
        lines.extend([_PLAN_TAKEOVER, ""])
    lines.extend(
        [
            _CONSENT_BOUNDARY,
            "",
            "Withheld boundary:",
            "",
            withheld,
        ]
    )
    return "\n".join(lines)


_PLAN_TAKEOVER = (
    "Review the carried draft against the task, rewrite it freely, then "
    "validate it and propose it with `sase plan propose`. Your proposal goes "
    "through normal validation, archive, custody, and approval. A carried "
    "draft keeps no stale review or format stamp; every stamp is recomputed "
    "when you propose."
)


def _format_withheld_boundary(
    questions: Sequence[Mapping[str, Any]] | None,
    extra_payload: Mapping[str, Any] | None,
    plan: Mapping[str, Any] | None = None,
) -> str:
    if questions:
        return "```json\n" + json.dumps(list(questions), indent=2) + "\n```"
    if plan is not None:
        return "```json\n" + json.dumps(dict(plan), indent=2) + "\n```"
    if extra_payload:
        return "```json\n" + json.dumps(dict(extra_payload), indent=2) + "\n```"
    return "(no withheld payload)"


__all__ = ["build_escalation_successor_prompt"]
