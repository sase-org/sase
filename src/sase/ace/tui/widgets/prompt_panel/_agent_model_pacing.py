"""Model provenance for the agent's Context card."""

from __future__ import annotations

from pathlib import Path

from rich.text import Text

from sase.agent.status_buckets import PRE_RUN_WAIT_STATUSES
from sase.llm_provider.model_label import recorded_model_value_text
from ...models.agent import Agent
from ._agent_display_state import DetailHeaderSummary


def queued_model_alias(agent: Agent) -> str | None:
    """Read the selected waiter's reservation on the detail worker only.

    The scan carries the final decision, but omits the runner's reservation
    and replay directives. Ordinary pool reservations are already binding.
    """
    if agent.status not in PRE_RUN_WAIT_STATUSES or agent.model_pacing:
        return None
    directory = agent.get_artifacts_dir()
    if not directory:
        return None
    from ...models._loaders._json_cache import load_json_cached

    try:
        data = load_json_cached(Path(directory) / "agent_meta.json")
    except (OSError, ValueError):
        return None
    reservation = (
        data.get("model_alias_reservation") if isinstance(data, dict) else None
    )
    if not isinstance(reservation, dict) or reservation.get("provisional") is not True:
        return None
    alias = reservation.get("alias")
    return alias if isinstance(alias, str) and alias else None


def paced_model_field(agent: Agent, summary: DetailHeaderSummary | None) -> Text | None:
    """Use only recorded facts, including when viewing an archived agent."""
    decision = agent.model_pacing
    if decision:
        alias = decision.get("size")
        reason = decision.get("sentence")
        if not isinstance(reason, str) or not reason.strip():
            return None
    elif summary and agent.status in PRE_RUN_WAIT_STATUSES:
        alias = summary.provisional_model_alias
        reason = None
    else:
        return None
    if not isinstance(alias, str) or not alias:
        return None
    value = recorded_model_value_text(
        agent.model,
        agent.llm_provider,
        agent.reasoning_effort,
        agent.model_alias or alias,
    )
    if value is None:
        return None
    field = Text()
    field.append("Model: ", style="bold #87D7FF")
    field.append_text(value)
    if reason:
        field.append(" · paced\n", style="#00D7AF")
        field.append("Why:   ", style="bold #87D7FF")
        field.append(reason + "\n")
    else:
        field.append(" · likely, decided at start\n", style="dim")
    return field
