"""Runner-side cleanup after a lean waiter comes back killed."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from sase.agent.cut_off import stop_was_requested
from sase.axe.run_agent_runner_refresh import RUNNER_CODE_REFRESHED_ENV
from sase.axe.run_agent_runner_signals import release_workspace_claim
from sase.axe.run_agent_runner_state import RunnerRunState
from sase.axe.runner_signals import mark_killed
from sase.bead.claims import read_bead_claim_marker
from sase.core.agent_artifact_index_lifecycle import (
    update_agent_artifact_index_for_marker_mutation,
)


def restore_killed_lean_wait_state(
    state: RunnerRunState,
    result: dict[str, object],
) -> None:
    """Restore durable runner identity and clean up after a requested kill.

    A waiter that was cut off keeps its wait, its release and its claim.
    """
    from sase.axe.agent_meta import read_live_agent_meta
    from sase.legacy_xprompt_names import SUBMITTED_PROMPT_FILENAME

    meta = read_live_agent_meta(state.artifacts_dir)
    state.agent_name = _optional_meta_string(meta, "name")
    state.agent_model = _optional_meta_string(meta, "model")
    state.agent_llm_provider = _optional_meta_string(meta, "llm_provider")
    state.agent_vcs_provider = _optional_meta_string(meta, "vcs_provider")
    state.agent_hidden = meta.get("hidden") is True
    state.held_bead_claim = read_bead_claim_marker(state.artifacts_dir)
    try:
        prompt = (Path(state.artifacts_dir) / SUBMITTED_PROMPT_FILENAME).read_text(
            encoding="utf-8"
        )
    except OSError:
        prompt = ""
    state.prompt = prompt
    state.submitted_prompt = prompt

    killed_at_value = result.get("killed_at")
    mark_killed(
        at=(
            float(killed_at_value)
            if isinstance(killed_at_value, (int, float))
            and not isinstance(killed_at_value, bool)
            else None
        )
    )
    os.environ.pop(RUNNER_CODE_REFRESHED_ENV, None)
    print("Lean waiter returned to runner (outcome=killed)", flush=True)
    if not stop_was_requested(state.artifacts_dir):
        return

    markers_changed = False
    for filename in ("waiting.json", "ready.json"):
        try:
            os.unlink(Path(state.artifacts_dir) / filename)
            markers_changed = True
        except OSError:
            pass
    if markers_changed:
        try:
            update_agent_artifact_index_for_marker_mutation(state.artifacts_dir)
        except Exception as exc:
            print(
                "Warning: Failed to refresh the artifact index after lean-wait "
                f"kill cleanup: {exc}",
                file=sys.stderr,
            )

    try:
        release_workspace_claim(
            state.project_file,
            state.workspace_num,
            workflow_name=state.workflow_name,
            cl_name=state.cl_name,
            is_home_mode=state.is_home_mode,
            workspace_dir=state.workspace_dir,
            artifacts_dir=state.artifacts_dir,
        )
    except Exception as exc:
        print(
            f"Warning: Failed to release the workspace claim after lean-wait kill: {exc}",
            file=sys.stderr,
        )


def _optional_meta_string(meta: dict[str, object], key: str) -> str | None:
    """Read a non-empty string from durable agent metadata."""
    value = meta.get(key)
    return value if isinstance(value, str) and value else None
