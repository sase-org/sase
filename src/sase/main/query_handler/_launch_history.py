"""Resolve what prompt history records for one ``sase run`` launch."""

import os
from collections.abc import Mapping
from typing import Any

from sase.history.prompt_store import PromptOrigin

#: Process marker set on every monitor-supervised command.
MONITOR_ID_ENV = "SASE_MONITOR_ID"

#: Marker set on every ToolRun child command. Mirrors
#: ``sase.tool.executor_process.TOOL_RUN_ID_ENV`` locally to avoid an import cycle.
TOOL_RUN_ID_ENV = "SASE_TOOL_RUN_ID"


def sase_run_history_origin(payload: Mapping[str, Any]) -> PromptOrigin:
    """Return the history origin for one ``sase run`` launch.

    The ingress environment decides it; the payload can only downgrade it.
    """
    return _payload_history_origin(payload, _sase_run_ingress_origin())


def _sase_run_ingress_origin() -> PromptOrigin:
    """Return the history origin for one ``sase run`` ingress launch.

    Monitor commands, gate commands, and nested ToolRun child commands reach
    ``sase run`` as automation, so they classify as ``generated`` (which the
    history writers drop). Every other terminal invocation classifies as
    ``typed``. A blank ToolRun marker counts as absent so it never suppresses
    human history.
    """
    from sase.notification_gates.command_runner import GATE_COMMAND_ENV

    if os.environ.get(MONITOR_ID_ENV):
        return "generated"
    if os.environ.get(GATE_COMMAND_ENV):
        return "generated"
    if os.environ.get(TOOL_RUN_ID_ENV):
        return "generated"
    return "typed"


def _payload_history_origin(
    payload: Mapping[str, Any], ingress_origin: PromptOrigin
) -> PromptOrigin:
    """Downgrade the ingress origin from a ``sase run`` payload, if asked.

    Only ``"generated"`` is honored, and it overrides the ingress origin;
    every other value (including ``"typed"``) is ignored so a payload can
    never upgrade automation back to human history.
    """
    if payload.get("history_origin") == "generated":
        return "generated"
    return ingress_origin


def payload_history_text(payload: Mapping[str, Any]) -> str | None:
    """Return the submitter's canonical text from a ``sase run`` payload.

    Only a non-empty string counts: it is the pre-rewrite text when the
    submitter rewrote the prompt before ``sase run`` (the TUI provider
    guard). Anything else means the launcher records the query itself.
    """
    value = payload.get("history_text")
    if isinstance(value, str) and value.strip():
        return value
    return None


def expand_history_text_best_effort(history_text: str) -> str:
    """Expand project tags in history text, keeping the literal on error."""
    if "+" not in history_text:
        return history_text
    try:
        from sase.project_tags import (
            expand_project_tags,
            validate_project_tags_for_launch,
        )

        validate_project_tags_for_launch(history_text)
        return expand_project_tags(history_text)
    except Exception:  # noqa: BLE001 - tags stay literal when catalog is cold.
        return history_text
