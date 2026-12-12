"""Origin-runner construction for the withheld-boundary publisher."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import json
import os
from pathlib import Path
from typing import Any

from sase.finalizers.owned_turn import SASE_FINALIZER_OWNED_TURN_ENV

_CREATOR_ENV_KEYS = (
    "SASE_AGENT_NAME",
    "SASE_ARTIFACTS_DIR",
    "SASE_AGENT",
    SASE_FINALIZER_OWNED_TURN_ENV,
)


def runner_for_origin(
    origin: str,
    *,
    ctx: Any | None,
    state: Any | None,
) -> tuple[Any, Any]:
    """Return the ``(ctx, state)`` pair that should publish for *origin*."""
    runner_ctx = ctx if ctx is not None else _exec_ctx_for_origin(origin)
    runner_state = state if state is not None else _loop_state_for_origin(origin)
    return runner_ctx, runner_state


def _read_meta(artifacts_dir: str) -> dict[str, Any]:
    try:
        raw = json.loads(
            (Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
        )
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
        return {}
    return dict(raw) if isinstance(raw, dict) else {}


def _exec_ctx_for_origin(artifacts_dir: str) -> Any:
    from sase.axe.run_agent_exec_types import AgentExecContext
    from sase.turns.settlement import project_name_from_artifacts_dir
    from sase.workflows.utils import get_project_file_path

    meta = _read_meta(artifacts_dir)
    project_name = project_name_from_artifacts_dir(artifacts_dir) or "unknown"
    timestamp = Path(artifacts_dir).name
    name = meta.get("name")
    agent_name = name.strip() if isinstance(name, str) and name.strip() else None
    cl_name = meta.get("cl_name")
    if not isinstance(cl_name, str) or not cl_name.strip():
        cl_name = agent_name or "unknown"
    workspace_num = meta.get("workspace_num")
    if type(workspace_num) is not int:
        workspace_num = 0
    workspace_dir = meta.get("workspace_dir")
    if not isinstance(workspace_dir, str) or not workspace_dir:
        workspace_dir = artifacts_dir
    model = meta.get("model")
    provider = meta.get("llm_provider")
    vcs_provider = meta.get("vcs_provider")
    return AgentExecContext(
        cl_name=cl_name,
        project_file=get_project_file_path(project_name),
        workspace_dir=workspace_dir,
        output_path=str(Path(artifacts_dir) / "output.log"),
        workspace_num=workspace_num,
        timestamp=timestamp,
        update_target="",
        project_name=project_name,
        is_home_mode=False,
        artifacts_dir=artifacts_dir,
        artifacts_timestamp=timestamp,
        vcs_tag=None,
        agent_name=agent_name,
        agent_model=model if isinstance(model, str) else None,
        agent_llm_provider=provider if isinstance(provider, str) else None,
        agent_vcs_provider=vcs_provider if isinstance(vcs_provider, str) else None,
        agent_hidden=bool(meta.get("hidden")),
        agent_meta=dict(meta),
        local_macros={},
    )


def _loop_state_for_origin(artifacts_dir: str) -> Any:
    from sase.axe.run_agent_exec_types import LoopState

    return LoopState(
        current_prompt="",
        current_role_suffix="",
        current_artifacts_dir=artifacts_dir,
        loop_outcome="completed",
        sdd_spec_path=None,
        original_prompt="",
    )


@contextmanager
def impersonate_creator(artifacts_dir: str, agent_name: str | None) -> Iterator[None]:
    """Run the publisher with the origin agent's creator environment."""
    previous = {key: os.environ.get(key) for key in _CREATOR_ENV_KEYS}
    os.environ["SASE_ARTIFACTS_DIR"] = artifacts_dir
    if agent_name:
        os.environ["SASE_AGENT_NAME"] = agent_name
    os.environ["SASE_AGENT"] = "1"
    os.environ.pop(SASE_FINALIZER_OWNED_TURN_ENV, None)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


__all__ = [
    "impersonate_creator",
    "runner_for_origin",
]
