"""Question escalation from a clan member, through the real attach resolver.

A clan member's dotted name (``<epic>.8``, ``<clan>.plan``) once read as a
session member of its clan, so the resolver named a different successor than the
runner and the withheld question fell open to the human. Nothing here stubs the
resolver, the successor's artifacts, or the incident ledger.
"""

from __future__ import annotations

from dataclasses import replace
import json
from pathlib import Path
from typing import Any

import pytest

from sase.agent.escalation_ledger import incident_by_id
from sase.agent.escalation_stage import stage_question_handoff
from sase.agent.staged_handoff import (
    read_adoption_receipt,
    write_staged_handoff,
    write_staged_handoff_response,
)
from sase.axe.run_agent_exec_staged import dispatch_completed_staged_handoff
from sase.notifications.store import load_notifications
from tests._escalation_helpers import withheld_questions
from tests.monitor._fixtures import make_starter_agent
from tests.test_staged_custody_adoption import make_custody_continuation

PROJECT = "sase"
CLAN = "bob-cli-xt"
CLAN_META = {"agent_clan": CLAN, "agent_clan_generation": "20261028110000"}


def _read_meta(artifacts_dir: str | Path) -> dict[str, Any]:
    return json.loads(
        (Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
    )


@pytest.mark.parametrize(
    ("member", "clan_meta", "esc_taken"),
    [
        (f"{CLAN}.8", CLAN_META, False),
        # The name alone must be enough: not every record carries its clan.
        (f"{CLAN}.8", {}, False),
        # A retired role spelling is ambiguous, so only the clan settles it.
        (f"{CLAN}.plan", CLAN_META, False),
        # An earlier escalation of the same session already holds ``--esc``.
        (f"{CLAN}.8", CLAN_META, True),
    ],
    ids=["numbered", "numbered-without-clan", "role-named", "esc-taken"],
)
def test_clan_member_question_escalates_to_its_own_successor(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    member: str,
    clan_meta: dict[str, str],
    esc_taken: bool,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setenv("SASE_AGENT", "1")
    expected_suffix = "--esc_2" if esc_taken else "--esc"
    if esc_taken:
        make_starter_agent(
            PROJECT,
            "20261028110000",
            f"{member}--esc",
            agent_session=member,
            role_suffix="--esc",
        )
    origin = make_starter_agent(
        PROJECT,
        "20261028120000",
        member,
        **clan_meta,
        workspace_dir=str(tmp_path),
        workspace_num=1,
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_questions.escalation_decision",
        lambda _request: {
            "verdict": "escalate",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "concrete": "claude/opus@xhigh",
            "provider_switched": False,
            "policy_digest": "v1",
        },
    )
    staged = stage_question_handoff(
        artifacts_dir=origin, questions=withheld_questions()
    ).record
    incident_id = staged["payload"]["escalation"]["incident_id"]
    write_staged_handoff(staged, artifacts_dir=origin)
    write_staged_handoff_response(staged["staged_id"], "response", artifacts_dir=origin)
    # Finalizer settlement has its own coverage; adoption starts once it passed.
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_dispatch.finalizer_settlement_refusal",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "sase.agent.escalation_adopt.publish_withheld_boundary",
        lambda *_a, **_k: pytest.fail("a launched escalation must not open a gate"),
    )
    continuation = make_custody_continuation(tmp_path, Path(origin))
    continuation = replace(
        continuation, ctx=replace(continuation.ctx, agent_name=member)
    )

    result = dispatch_completed_staged_handoff(origin, continuation)

    assert result is not None and result.adopted
    assert result.outcome is None
    receipt = read_adoption_receipt(origin)
    assert receipt is not None and "escalation_fallback" not in receipt["refs"]
    incident = incident_by_id(incident_id)
    assert incident is not None and incident["state"] == "launched"
    assert incident["successor"] == f"{member}{expected_suffix}"
    assert load_notifications() == []

    successor = _read_meta(continuation.state.current_artifacts_dir)
    assert successor["name"] == f"{member}{expected_suffix}"
    assert successor["role_suffix"] == expected_suffix
    assert successor["agent_session_role"] == "esc"
    assert successor["agent_session"] == member
    assert successor["piped_from"] == member
    renamed_origin = _read_meta(origin)
    assert renamed_origin["name"].startswith(f"{member}--")
    assert renamed_origin["agent_session"] == member
