"""An accepted-but-failed gate turn takes its declared ``failed`` branch.

When an accepted option's command fails and the gate's turn block declares
``branches.failed``, the gate turn settles ``failed`` and launches that
branch's follow-up exactly once, whether the answering process settles it
directly or a later reclaim pass finds it. A gate that declares no
``failed`` branch keeps the human-recoverable pending state (resume,
restart, cancel).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.gate_turn.failed_branch import settle_accepted_failed_branch
from sase.gate_turn.reclaim import reclaim_pending_gate_turns
from sase.gate_turn.store import read_gate_turn_marker
from sase.main.gate_handler import handle_gate_command
from sase.notification_gates.decision import accept_gate_decision
from sase.notification_gates.executor import execute_gate_selection
from sase.notification_gates.failure_notifications import GATE_EXECUTION_FAILED_ACTION
from sase.notification_gates.hashing import load_and_verify_bundle
from sase.notification_gates.models import GateError
from sase.notification_gates.service import create_gate
from sase.notifications.store import load_notifications
from sase.turns.followup import FollowupLaunchResult
from tests.gate_turn._settlement_followup_helpers import (
    DEFAULT_TURN,
    FAILED_BRANCH_TURN,
    gate_spec,
    make_gate_turn_member,
    sandbox_home,
)
from tests.main.parser_cli_helpers import parse_sase_args

__all__ = ["sandbox_home"]


class _Launches:
    """Count follow-up launches and record the settled state each one saw."""

    def __init__(self) -> None:
        self.states: list[str] = []
        self.prompts: list[str] = []

    def __call__(
        self, artifacts_dir: str, meta: dict[str, Any], **kwargs: Any
    ) -> FollowupLaunchResult:
        from sase.axe.run_agent_helpers_artifacts import update_meta_field

        self.states.append(str(kwargs["gate_state"]))
        self.prompts.append(str(kwargs["policy"].prompt))
        meta["gate_followup_agent"] = "lane--1"
        update_meta_field(artifacts_dir, "gate_followup_agent", "lane--1")
        return FollowupLaunchResult(launched=True, agent_name="lane--1")


@pytest.fixture
def launches(monkeypatch: pytest.MonkeyPatch) -> _Launches:
    recorder = _Launches()
    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", recorder
    )
    return recorder


def _failed_gate(request_id: str, *, turn: dict[str, Any]) -> tuple[Path, str]:
    """Create a turn-backed gate whose accepted ``cleanup`` command fails.

    Runs the executor directly, which records the failure but never settles
    the gate turn -- the state a crashed answering process leaves behind.
    """
    gate = create_gate(gate_spec(request_id, turn=turn, failing_options=("cleanup",)))
    artifacts_dir = make_gate_turn_member(request_id, gate.bundle_path, turn=turn)
    with pytest.raises(GateError) as failed:
        execute_gate_selection(gate.bundle_path, ["cleanup"], {}, source="test")
    assert failed.value.code == "command_failed"
    return gate.bundle_path, artifacts_dir


def _meta(artifacts_dir: str) -> dict[str, Any]:
    return json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())


def _failure_notifications(request_id: str) -> list[Any]:
    return [
        notification
        for notification in load_notifications(include_dismissed=True)
        if notification.action == GATE_EXECUTION_FAILED_ACTION
        and notification.action_data.get("request_id") == request_id
    ]


def _answer(request_id: str, option: str) -> int:
    args = parse_sase_args(
        [
            "gate",
            "answer",
            "--id",
            request_id,
            "--kind",
            "custom",
            "--option",
            option,
            "--no-detach",
        ]
    )
    with pytest.raises(SystemExit) as exit_info:
        handle_gate_command(args)
    return int(exit_info.value.code or 0)


def test_reclaim_takes_the_declared_failed_branch_exactly_once(
    gate_home: Path, launches: _Launches
) -> None:
    """A crash between recording the failure and settling converges on reclaim."""
    request_id = "failed-branch-reclaim"
    _bundle, artifacts_dir = _failed_gate(request_id, turn=FAILED_BRANCH_TURN)
    assert _meta(artifacts_dir)["gate_execution_failure"]["code"] == "command_failed"

    summary = reclaim_pending_gate_turns(project="proj")

    assert summary.failed == 1
    assert summary.accepted_failed == 0
    assert launches.states == ["failed"]
    assert launches.prompts == ["Repair the failed cleanup."]
    meta = _meta(artifacts_dir)
    assert meta["gate_state"] == "failed"
    assert meta["gate_stop_status"] == "FAILED"
    assert meta["gate_followup_agent"] == "lane--1"
    assert "gate_execution_failure" not in meta
    done = json.loads((Path(artifacts_dir) / "done.json").read_text())
    assert done["gate_state"] == "failed"
    assert "command_failed" in done["reason"]
    decision = (Path(artifacts_dir) / "gate_decision.md").read_text()
    assert "Gate state: failed" in decision

    again = reclaim_pending_gate_turns(project="proj")

    assert again.scanned == 0
    assert again.failed == 0
    assert launches.states == ["failed"]
    assert len(_failure_notifications(request_id)) == 1


def test_reclaim_keeps_an_undeclared_failed_gate_recoverable(
    gate_home: Path, launches: _Launches
) -> None:
    request_id = "failed-branch-undeclared"
    _bundle, artifacts_dir = _failed_gate(request_id, turn=DEFAULT_TURN)

    summary = reclaim_pending_gate_turns(project="proj")

    assert summary.accepted_failed == 1
    assert summary.failed == 0
    assert launches.states == []
    meta = _meta(artifacts_dir)
    assert meta["gate_state"] == "pending"
    failure = meta["gate_execution_failure"]
    assert failure["resume_command"].endswith("--resume")
    assert failure["restart_command"].endswith("--restart")
    assert failure["cancel_command"]
    assert not (Path(artifacts_dir) / "done.json").exists()
    assert settle_accepted_failed_branch(_record(artifacts_dir)) is None
    assert launches.states == []


def test_cli_answer_takes_the_declared_failed_branch_and_still_reports_failure(
    gate_home: Path, launches: _Launches
) -> None:
    request_id = "failed-branch-cli"
    gate = create_gate(
        gate_spec(request_id, turn=FAILED_BRANCH_TURN, failing_options=("cleanup",))
    )
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=FAILED_BRANCH_TURN
    )

    assert _answer(request_id, "cleanup") != 0

    assert launches.states == ["failed"]
    assert _meta(artifacts_dir)["gate_state"] == "failed"
    assert len(_failure_notifications(request_id)) == 1

    summary = reclaim_pending_gate_turns(project="proj")

    assert summary.scanned == 0
    assert launches.states == ["failed"]
    assert len(_failure_notifications(request_id)) == 1


def test_cli_answer_without_a_failed_branch_leaves_the_gate_pending(
    gate_home: Path, launches: _Launches
) -> None:
    request_id = "failed-branch-cli-undeclared"
    gate = create_gate(
        gate_spec(request_id, turn=DEFAULT_TURN, failing_options=("cleanup",))
    )
    artifacts_dir = make_gate_turn_member(
        request_id, gate.bundle_path, turn=DEFAULT_TURN
    )

    assert _answer(request_id, "cleanup") != 0

    assert launches.states == []
    # The decision run marked the turn ``settling`` when the command started;
    # without a failed branch it stays non-terminal, parked on its failure.
    assert _record(artifacts_dir).is_terminal is False
    assert not (Path(artifacts_dir) / "done.json").exists()
    assert _meta(artifacts_dir)["gate_execution_failure"]["code"] == "command_failed"


def test_a_second_settle_attempt_never_relaunches(
    gate_home: Path, launches: _Launches
) -> None:
    _bundle, artifacts_dir = _failed_gate(
        "failed-branch-twice", turn=FAILED_BRANCH_TURN
    )
    record = _record(artifacts_dir)

    first = settle_accepted_failed_branch(record)
    second = settle_accepted_failed_branch(record)

    assert first is not None and first.gate_state == "failed"
    assert second is None
    assert launches.states == ["failed"]


def test_a_reaccepted_decision_is_never_settled_from_a_stale_failure(
    gate_home: Path, launches: _Launches
) -> None:
    """Revalidation under the lock: a superseding answer wins over the failure."""
    bundle, artifacts_dir = _failed_gate(
        "failed-branch-superseded", turn=FAILED_BRANCH_TURN
    )
    record = _record(artifacts_dir)
    accept_gate_decision(bundle, ["reject"], {})

    assert settle_accepted_failed_branch(record) is None
    assert launches.states == []
    assert _meta(artifacts_dir)["gate_state"] == "pending"


def test_reclaim_launches_a_declared_timeout_branch_on_timeout(
    gate_home: Path, launches: _Launches
) -> None:
    turn: dict[str, Any] = {
        **DEFAULT_TURN,
        "branches": {"timeout": {"prompt": "Handle the unanswered cleanup."}},
    }
    request_id = "timeout-branch-reclaim"
    spec = gate_spec(request_id, turn=turn, timeout=60.0)
    gate = create_gate(spec)
    artifacts_dir = make_gate_turn_member(request_id, gate.bundle_path, turn=turn)
    envelope, _adapter = load_and_verify_bundle(gate.bundle_path)
    deadline = float(envelope["created_at_unix"]) + float(
        envelope["gate_timeout_seconds"]
    )

    summary = reclaim_pending_gate_turns(
        project="proj", now=deadline + 1, grace_seconds=300
    )

    assert summary.timed_out == 1
    assert launches.states == ["timeout"]
    assert launches.prompts == ["Handle the unanswered cleanup."]
    assert _meta(artifacts_dir)["gate_state"] == "timeout"

    reclaim_pending_gate_turns(project="proj", now=deadline + 2, grace_seconds=300)

    assert launches.states == ["timeout"]


def _record(artifacts_dir: str) -> Any:
    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None
    return record
