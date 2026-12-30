"""Plan and epic reviews name the model that wrote the plan."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.notification_gates.service import create_gate
from sase.notifications.store import load_notifications
from sase.plan_gate_turn.create import create_plan_gate_turn
from tests._axe_run_agent_exec_plan_helpers import make_ctx, make_state
from tests._plan_gate_fixtures import (
    plan_gate_home,  # noqa: F401 (registers the gate_home fixture)
    write_plan,
)
from tests.plan_validation_helpers import VALID_EPIC_PLAN, VALID_TALE_PLAN

_ASTRA = {
    "model": "gpt-6.3-astra",
    "llm_provider": "codex",
    "reasoning_effort": "xhigh",
}


class _GateCreated(Exception):
    """Stop after the review notification exists."""


def _write_meta(artifacts_dir: str | Path, meta: dict[str, Any]) -> str:
    Path(artifacts_dir).mkdir(exist_ok=True)
    (Path(artifacts_dir) / "agent_meta.json").write_text(
        json.dumps(meta), encoding="utf-8"
    )
    return str(artifacts_dir)


def _staged_context(creator: dict[str, Any]) -> dict[str, Any]:
    return {
        "request_timestamp": 1.0,
        "creator": {"agent_name": "planner", **creator},
        "plan": {"auto_action": None, "auto_argument": None, "auto_policy": None},
    }


def _review_model(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    plan_text: str,
    turn_meta: dict[str, Any],
    approval_context: dict[str, Any] | None = None,
) -> tuple[str | None, dict[str, str]]:
    """Return the review's action and model fields from the stored notification."""

    def publish_gate(request: dict[str, Any], **_kwargs: Any) -> None:
        create_gate({key: value for key, value in request.items() if key != "turn"})
        raise _GateCreated

    monkeypatch.setattr("sase.plan_gate_turn.create.create_gate_turn", publish_gate)
    monkeypatch.setattr(
        "sase.plan_gate_turn.create.list_gate_turns", lambda **_kwargs: []
    )
    work = home / "work"
    work.mkdir()
    ctx = make_ctx(work, agent_model="opus")
    state = make_state(work)
    _write_meta(state.current_artifacts_dir, turn_meta)

    with pytest.raises(_GateCreated):
        create_plan_gate_turn(
            str(write_plan(home, "plan.md", plan_text)),
            session_id="plan-1",
            ctx=ctx,
            state=state,
            agent_runtime="1m",
            approval_context=approval_context,
            allow_auto=approval_context is not None,
        )

    [row] = load_notifications()
    return row.action, {k: row.action_data[k] for k in _ASTRA if k in row.action_data}


@pytest.mark.parametrize("staged", [False, True], ids=["live", "staged"])
@pytest.mark.parametrize(
    ("plan_text", "action"),
    [(VALID_TALE_PLAN, "PlanApproval"), (VALID_EPIC_PLAN, "EpicApproval")],
    ids=["tale", "epic"],
)
def test_review_names_the_planners_recorded_model(
    gate_home: Path,
    monkeypatch: pytest.MonkeyPatch,
    plan_text: str,
    action: str,
    staged: bool,
) -> None:
    other = {"model": "sonnet", "llm_provider": "claude", "reasoning_effort": "low"}
    context = None
    if staged:
        creator_dir = _write_meta(gate_home / "creator", _ASTRA)
        context = _staged_context(
            {
                "artifacts_dir": creator_dir,
                "agent_model": "opus",
                "agent_llm_provider": "claude",
            }
        )

    reviewed = _review_model(
        gate_home,
        monkeypatch,
        plan_text=plan_text,
        turn_meta=other if staged else _ASTRA,
        approval_context=context,
    )

    assert reviewed == (action, _ASTRA)


def test_staged_review_without_a_record_uses_the_saved_creator_model(
    gate_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    context = _staged_context(
        {
            "artifacts_dir": str(gate_home / "gone"),
            "agent_model": "gpt-6.3-astra",
            "agent_llm_provider": "codex",
        }
    )

    _, fields = _review_model(
        gate_home,
        monkeypatch,
        plan_text=VALID_TALE_PLAN,
        turn_meta={"model": "sonnet", "reasoning_effort": "low"},
        approval_context=context,
    )

    assert fields == {"model": "gpt-6.3-astra", "llm_provider": "codex"}
