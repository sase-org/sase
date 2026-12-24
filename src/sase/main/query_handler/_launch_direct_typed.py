"""Admit ``sase run`` prompts that take the direct typed launch path."""

import sys
from collections.abc import Mapping, Sequence
from typing import Any

from sase.history.prompt_store import PromptOrigin

from ._launch_results import emit_failed_launch_result
from ._launch_vcs_mru import record_launched_vcs_macro_usage


def dispatch_direct_typed_launch_if_active(
    query: str,
    *,
    payload: Mapping[str, Any],
    allow_force_reuse: bool,
    unresolved_names: Sequence[str],
    history_query: str | None = None,
    history_origin: PromptOrigin | None = "typed",
    provenance_surface: str | None = None,
) -> None:
    """Admit a direct typed launch, or return so the legacy path can run.

    *history_query* is the pre-rewrite root prompt the human submitted; it is
    what history records, since these launches bypass the launcher that would
    otherwise record it (and would only see the rewritten prompt).
    """
    from sase.agent.direct_typed_launch import (
        dispatch_direct_typed_launch,
        typed_launch_run_message,
        typed_launch_run_payload,
    )
    from sase.agent.launch_request import LaunchRequestError

    source_surface = str(payload.get("source_surface") or "")
    if not source_surface:
        source_surface = "ace" if allow_force_reuse else "cli"
    raw_inputs = payload.get("inputs")
    safe_inputs = raw_inputs if isinstance(raw_inputs, dict) else None
    recorded_query = history_query if history_query is not None else query
    try:
        dispatched = dispatch_direct_typed_launch(
            query,
            source_surface=source_surface,
            safe_inputs=safe_inputs,
            prompt_origin=history_origin,
            prompt_source_surface=provenance_surface or source_surface,
        )
    except LaunchRequestError as exc:
        from sase.history.prompt import record_failed_launch_prompt

        record_failed_launch_prompt(recorded_query, origin=history_origin)
        emit_failed_launch_result(str(exc))
        sys.exit(1)
    if dispatched is None:
        return
    result, bundle_dir = dispatched
    from sase.history.prompt import add_or_update_prompt

    add_or_update_prompt(recorded_query, allow_short=True, origin=history_origin)
    message = typed_launch_run_message(result)
    result_payload = typed_launch_run_payload(
        result,
        bundle_dir,
        unresolved_names=tuple(unresolved_names),
    )
    print(message)
    for item in result.results:
        print(f"Agent started (PID {item.pid})")
    record_launched_vcs_macro_usage(query)
    from sase.ops.commands.run import emit_run_launch_result

    emit_run_launch_result(success=True, message=message, payload=result_payload)
    sys.exit(0)
