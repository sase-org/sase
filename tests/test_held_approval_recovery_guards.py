"""Held approvals that recovery must refuse to reopen."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.agent._staged_handoff_approval import STAGED_APPROVAL_CONTEXT_FILENAME
from sase.agent.staged_handoff import (
    STAGED_HANDOFF_RECEIPT_FILENAME,
    STAGED_HANDOFF_RESPONSE_FILENAME,
    STAGED_SUCCESSOR_FILENAME,
)
from sase.axe.run_agent_exec_staged_recovery import recover_staged_handoff
from sase.axe.staged_handoff_notifications import held_handoff_remedy
from sase.plan_approval_receipts import receipt_path_for
from tests._agent_auto_restart_healer_helpers import healer_tmp_home as healer_tmp_home
from tests._held_approval_recovery_helpers import (
    NAME,
    PLAN,
    held_approval_project as held_approval_project,
    hold_approval,
)
from tests._held_handoff_helpers import read_json, write_json


@pytest.mark.parametrize(
    "problem",
    [
        "alive",
        "unknown",
        "unsettled",
        "canceled",
        "successor",
        "missing",
        "response",
        "partial",
        "wrong_member",
        "stamp",
        "store",
        "receipt",
        "invalid_receipt",
        "claim",
        "killed",
    ],
)
def test_unsafe_recovery_holds(
    project: Path, problem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    origin = hold_approval(project, number=int(problem == "claim"))
    plan = project / "202612" / "saved.md"
    if problem in ("alive", "unknown", "killed"):
        meta = read_json(origin / "agent_meta.json")
        if problem == "killed":
            meta["handoff_protocol"] = "killed"
        else:
            meta["pid"] = os.getpid() if problem == "alive" else None
        write_json(origin / "agent_meta.json", meta)
    elif problem == "unsettled":
        (origin / "finalizer_result.json").unlink()
    elif problem == "canceled":
        monkeypatch.setattr(
            "sase.axe.run_agent_exec_staged_recovery.canceled_start",
            lambda _: MagicMock(reason="canceled"),
        )
    elif problem == "successor":
        (origin / STAGED_SUCCESSOR_FILENAME).write_text("bad")
    elif problem == "response":
        (origin / STAGED_HANDOFF_RESPONSE_FILENAME).unlink()
    elif problem == "partial":
        path = origin / STAGED_HANDOFF_RESPONSE_FILENAME
        write_json(path, {**read_json(path), "partial": True})
    elif problem == "missing":
        (origin / STAGED_APPROVAL_CONTEXT_FILENAME).unlink()
    elif problem == "wrong_member":
        snapshot = read_json(origin / STAGED_APPROVAL_CONTEXT_FILENAME)
        snapshot["creator"]["agent_name"] = "somebody"
        write_json(origin / STAGED_APPROVAL_CONTEXT_FILENAME, snapshot)
    elif problem == "stamp":
        plan.write_text(PLAN.replace("tier: tale", "tier: tale\ndecided_by: reviewer"))
    elif problem == "store":
        store = project.parents[1] / "plans-store" / "202612"
        store.mkdir()
        (store / plan.name).write_text(PLAN)
    elif problem in ("receipt", "invalid_receipt"):
        write_json(
            receipt_path_for(plan),
            {"plan_path": str(plan), "approved_at": "2026-12-29", "action": "approve"}
            if problem == "receipt"
            else {},
        )
    elif problem == "claim":
        with (project / "proj.sase").open("a") as stream:
            stream.write("RUNNING:\n  #1 | ace-run | 123 | work | 20261226141111\n")
    before = read_json(origin / STAGED_HANDOFF_RECEIPT_FILENAME)
    result = recover_staged_handoff(str(origin), mode="explicit")
    assert not result.adopted
    assert read_json(origin / STAGED_HANDOFF_RECEIPT_FILENAME) == before
    assert not read_json(origin / "agent_meta.json").get("gate_id")
    remedy = str(held_handoff_remedy(str(origin)))
    if problem in ("missing", "response"):
        assert f"sase plan approve {plan}" in remedy
    if problem in (
        "stamp",
        "store",
        "receipt",
        "unsettled",
        "killed",
        "successor",
        "invalid_receipt",
    ):
        assert "readopt" not in remedy and "plan approve" not in remedy


@pytest.mark.parametrize("kind", ["plan", "questions"])
def test_reuse_refuses_answered_gate(project: Path, kind: str) -> None:
    origin = hold_approval(project, kind)
    held = read_json(origin / STAGED_HANDOFF_RECEIPT_FILENAME)
    result = recover_staged_handoff(str(origin), mode="explicit")
    assert result.adopted and result.destination, result
    gate = read_json(
        Path(result.destination["member_artifacts_dir"]) / "agent_meta.json"
    )
    write_json(origin / STAGED_HANDOFF_RECEIPT_FILENAME, held)
    write_json(Path(gate["gate_bundle_path"]) / "response.json", {})
    assert not recover_staged_handoff(str(origin), mode="explicit").adopted
    assert "existing gate" in str(held_handoff_remedy(str(origin)))
    assert read_json(origin / STAGED_HANDOFF_RECEIPT_FILENAME) == held


@pytest.mark.parametrize("decision", ["handled", "open", "unreadable"])
def test_pending_store_evidence(
    project: Path, monkeypatch: pytest.MonkeyPatch, decision: str
) -> None:
    origin = hold_approval(project)
    plan = project / "202612" / "saved.md"

    def history(**kw: Any) -> dict[str, Any]:
        if decision == "unreadable":
            raise OSError("history unavailable")
        return {
            "actions": {
                "other": {
                    "state": "already_handled" if decision == "handled" else "pending",
                    "handled_action": "approve" if decision == "handled" else None,
                    "action_data": {
                        "original_plan_file": str(plan),
                        "session_id": "other",
                    },
                }
            }
        }

    monkeypatch.setattr(
        "sase.notifications.pending_actions.read_pending_action_store", history
    )
    assert not recover_staged_handoff(str(origin), mode="explicit").adopted
    remedy = str(held_handoff_remedy(str(origin)))
    assert "readopt" not in remedy and "plan approve" not in remedy
    if decision == "open":
        assert "other" in remedy


def test_concurrent_direct_approval_wins(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from sase.agent import held_plan
    from sase.main import plan_direct_approval_run

    origin = hold_approval(project)
    archive = project / "202612" / "saved.md"
    waiting = Event()
    lock = held_plan.approval_lock

    def locked(plan: Path) -> Any:
        waiting.set()
        return lock(plan)

    def approve(plan: Any, path: Path) -> None:
        monkeypatch.setattr(held_plan, "approval_lock", locked)
        attempts.append(
            pool.submit(recover_staged_handoff, str(origin), mode="explicit")
        )
        assert waiting.wait(timeout=10)
        path.write_text(PLAN.replace("tier: tale", "tier: tale\ndecided_by: reviewer"))
        assert not attempts[0].done()

    attempts: list[Any] = []
    monkeypatch.delenv("SASE_AGENT", raising=False)
    monkeypatch.setattr(plan_direct_approval_run, "_approve_locked", approve)
    with ThreadPoolExecutor(max_workers=1) as pool:
        plan_direct_approval_run.execute_direct_approval(
            MagicMock(source_path=archive, gate=None)
        )
    result = attempts[0].result()
    assert not result.adopted and "reviewer" in str(result.reason)


def test_cancel_cannot_be_acknowledged_by_cli(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agents import cli_readopt

    origin = hold_approval(project)
    accept = MagicMock()
    monkeypatch.setattr(cli_readopt, "_resolve_origin", lambda _: (str(origin), None))
    monkeypatch.setattr(cli_readopt, "accept_canceled_bead", accept)
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_recovery.canceled_start",
        lambda _: MagicMock(reason="canceled"),
    )
    assert cli_readopt.handle_agent_readopt(MagicMock(agent=NAME, json=True)) == 1
    accept.assert_not_called()
