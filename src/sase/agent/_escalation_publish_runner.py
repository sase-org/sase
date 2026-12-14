"""Origin-runner construction for the withheld-boundary publisher.

An offline republish (the chop, or the TUI's Ask now) has no live runner, so
the origin's identity, prompts, and VCS tag are recovered from its artifacts.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
from typing import Any

from sase.finalizers.owned_turn import SASE_FINALIZER_OWNED_TURN_ENV
from sase.plan_chain import (
    agent_session_base,
    agent_session_value,
    canonical_plan_chain_suffix,
)

_CREATOR_ENV_KEYS = (
    "SASE_AGENT_NAME",
    "SASE_ARTIFACTS_DIR",
    "SASE_AGENT",
    SASE_FINALIZER_OWNED_TURN_ENV,
)


@dataclass(frozen=True)
class _OriginRunner:
    """The runner facts that publish one withheld boundary."""

    ctx: Any
    state: Any
    creator_name: str | None
    republish: bool


def runner_for_origin(
    origin: str,
    *,
    ctx: Any | None,
    state: Any | None,
) -> _OriginRunner:
    """Return the live runner, or one rebuilt from the finished *origin*."""
    if ctx is not None and state is not None:
        return _OriginRunner(
            ctx=ctx, state=state, creator_name=ctx.agent_name, republish=False
        )
    meta = _ensure_session_member(origin)
    prompt = _recover_origin_prompt(origin)
    return _OriginRunner(
        ctx=_exec_ctx_for_origin(origin, meta=meta, prompt=prompt),
        state=_loop_state_for_origin(origin, meta=meta, prompt=prompt),
        creator_name=_meta_text(meta, "name"),
        republish=True,
    )


def _read_meta(artifacts_dir: str) -> dict[str, Any]:
    try:
        raw = json.loads(
            (Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
        )
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
        return {}
    return dict(raw) if isinstance(raw, dict) else {}


def _meta_text(meta: Mapping[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = meta.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _ensure_session_member(origin: str) -> dict[str, Any]:
    """Return origin metadata once it names a durable session member.

    Creating the gate promotes a bare origin anyway. Promoting first keeps the
    gate's recorded source member equal to the member that really exists.
    """
    meta = _read_meta(origin)
    name = _meta_text(meta, "name")
    if name is None or agent_session_value(meta):
        return meta
    from sase.agent._agent_session_promotion import promote_agent_to_agent_session

    promote_agent_to_agent_session(origin, name)
    return _read_meta(origin)


def _recover_origin_prompt(origin: str) -> str:
    """Return the prompt the origin was running, newest evidence first."""
    from sase.agent.staged_handoff import STAGED_SUCCESSOR_ORIGIN_PROMPT_FILENAME
    from sase.legacy_xprompt_names import (
        SUBMITTED_PROMPT_FILENAME,
        resolve_raw_prompt_path,
    )

    root = Path(origin)
    for path in (
        root / STAGED_SUCCESSOR_ORIGIN_PROMPT_FILENAME,
        resolve_raw_prompt_path(root),
        root / SUBMITTED_PROMPT_FILENAME,
    ):
        if path is None:
            continue
        try:
            prompt = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        if prompt.strip():
            return prompt
    return ""


def _origin_vcs_tag(meta: Mapping[str, Any], prompt: str) -> str | None:
    """Return the origin's live VCS tag, with its trailing space."""
    from sase.turns.followup_launch import vcs_ref_from_meta

    recorded = vcs_ref_from_meta(meta)
    if recorded is not None:
        workflow, ref = recorded
        return f"#{workflow}:{ref} "
    if not prompt:
        return None
    from sase.project_tags import (
        effective_find_vcs_workflow_tag,
        effective_vcs_workflow_tag,
    )

    return effective_vcs_workflow_tag(prompt) or effective_find_vcs_workflow_tag(prompt)


def _exec_ctx_for_origin(
    artifacts_dir: str, *, meta: Mapping[str, Any], prompt: str
) -> Any:
    from sase.axe.run_agent_exec_types import AgentExecContext
    from sase.turns.settlement import project_name_from_artifacts_dir
    from sase.workflows.utils import get_project_file_path

    project_name = project_name_from_artifacts_dir(artifacts_dir) or "unknown"
    timestamp = Path(artifacts_dir).name
    name = _meta_text(meta, "name")
    session = agent_session_value(meta)
    # A live runner keeps the session base as its name; the member suffix
    # travels separately in the loop state.
    agent_name = (
        session.strip()
        if isinstance(session, str) and session.strip()
        else agent_session_base(name, agent_clan=meta.get("agent_clan")) or name
    )
    workspace_num = meta.get("workspace_num")
    return AgentExecContext(
        cl_name=_meta_text(meta, "cl_name", "patch_name", "changespec_name")
        or agent_name
        or "unknown",
        project_file=get_project_file_path(project_name),
        workspace_dir=_meta_text(meta, "workspace_dir") or artifacts_dir,
        output_path=str(Path(artifacts_dir) / "output.log"),
        workspace_num=workspace_num if type(workspace_num) is int else 0,
        timestamp=timestamp,
        update_target="",
        project_name=project_name,
        is_home_mode=False,
        artifacts_dir=artifacts_dir,
        artifacts_timestamp=timestamp,
        vcs_tag=_origin_vcs_tag(meta, prompt),
        agent_name=agent_name,
        agent_model=_meta_text(meta, "model"),
        agent_llm_provider=_meta_text(meta, "llm_provider"),
        agent_vcs_provider=_meta_text(meta, "vcs_provider"),
        agent_hidden=bool(meta.get("hidden")),
        agent_meta=dict(meta),
        local_macros={},
    )


def _loop_state_for_origin(
    artifacts_dir: str, *, meta: Mapping[str, Any], prompt: str
) -> Any:
    from sase.axe.run_agent_exec_types import LoopState

    return LoopState(
        current_prompt=prompt,
        current_role_suffix=canonical_plan_chain_suffix(meta.get("role_suffix")) or "",
        current_artifacts_dir=artifacts_dir,
        loop_outcome="completed",
        sdd_spec_path=None,
        original_prompt=prompt,
        question_base_prompt=prompt,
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
