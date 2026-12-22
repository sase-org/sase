"""Commit-expectation settlement when an assignment's chain reaches a gate turn.

A stamped agent that stages a gate hands its assignment to the gate member.
When the gate settles, a launched follow-up keeps the assignment ``pending``
for the successor to settle; a gate that ends with no follow-up settles the
assignment as a dead chain with the gate's terminal state as its cause.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from sase.core.agent_artifact_paths import canonical_agent_artifact_path
from sase.finalizers import _commit_expectation_member_turns as member_turns
from sase.finalizers import commit_expectation_facts as facts_module
from sase.finalizers import commit_expectation_publish as publish
from sase.finalizers import commit_expectation_settlement as settlement
from sase.finalizers.commit_expectation_facts import _AssignedBeadFact
from sase.finalizers.commit_expectation_publish import NOTIFICATION_SENDER
from sase.finalizers.commit_expectation_settlement import (
    COMMIT_EXPECTATION_STATUS_FILENAME,
    latest_commit_expectation_record,
    read_commit_expectation_record,
    settle_agent_turn_commit_expectation,
)
from sase.gate_turn._settlement_support import settle_gate_commit_expectation
from sase.gate_turn.failed_branch import settle_accepted_failed_branch
from sase.gate_turn.settlement import settle_gate_turn
from sase.gate_turn.store import read_gate_turn_marker
from sase.notification_gates.executor import execute_gate_selection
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

__all__ = ["sandbox_home"]

PROJECT = "proj"
CREATOR_TS = "20260812120000"
ASSIGNMENT = "a" * 32
SHA = "c" * 40
#: ``reject`` explicitly declares no follow-up; ``cleanup`` inherits ``next``.
REJECT_ENDS_TURN: dict[str, Any] = {
    **DEFAULT_TURN,
    "branches": {"reject": {"prompt": None}},
}


@pytest.fixture(autouse=True)
def _open_assigned_beads(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SASE_SDD_BEADS_DIR", raising=False)
    monkeypatch.setattr(
        facts_module,
        "_read_assigned_bead",
        lambda bead_id, _dir, _meta: _AssignedBeadFact(bead_id=bead_id, closed=False),
    )


@pytest.fixture
def notes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    written: list[tuple[str, str, str]] = []

    def _writer(project: str, bead_id: str, text: str) -> None:
        written.append((project, bead_id, text))

    monkeypatch.setattr(publish, "_append_bead_note", _writer)
    return written


@pytest.fixture
def launches(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Record follow-up launches instead of starting a provider."""
    launched: list[str] = []

    def _launcher(
        artifacts_dir: str, meta: dict[str, Any], **kwargs: Any
    ) -> FollowupLaunchResult:
        from sase.axe.run_agent_helpers_artifacts import update_meta_field

        launched.append(str(kwargs["gate_state"]))
        meta["gate_followup_agent"] = "lane--1"
        update_meta_field(artifacts_dir, "gate_followup_agent", "lane--1")
        return FollowupLaunchResult(launched=True, agent_name="lane--1")

    monkeypatch.setattr(
        "sase.gate_turn.handoff_launch.launch_gate_followup_agent", _launcher
    )
    return launched


def _stamp() -> dict[str, Any]:
    return {
        "mode": "required",
        "source": "tag:work_phase_bead",
        "assignment_id": ASSIGNMENT,
        "inherited_from": None,
    }


def _creator(*, committed: bool = False, stamped: bool = True) -> dict[str, Any]:
    """Write the gating creator's turn; return the metadata its gate inherits."""
    path = canonical_agent_artifact_path(PROJECT, "ace-run", CREATOR_TS)
    path.mkdir(parents=True)
    meta: dict[str, Any] = {"name": "lane--0", "phase_bead_id": "e1.1"}
    if stamped:
        meta["commit_expectation"] = _stamp()
    (path / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if committed:
        marker = {
            "method": "create_commit",
            "run_id": "run",
            "cwd": "/repo",
            "result": SHA,
            "commit_sha": SHA,
            "pushed": True,
        }
        (path / "commit_results.json").write_text(json.dumps([marker]))
    assert (
        settle_agent_turn_commit_expectation(str(path), loop_outcome="gated") is None
    ) is not stamped
    return meta


def _gate(
    request_id: str,
    *,
    turn: dict[str, Any] = REJECT_ENDS_TURN,
    committed: bool = False,
    stamped: bool = True,
    failing_options: tuple[str, ...] = (),
) -> tuple[Path, Path]:
    """Create a stamped creator's turn-backed gate; return its bundle and member."""
    creator_meta = _creator(committed=committed, stamped=stamped)
    gate = create_gate(
        gate_spec(request_id, turn=turn, failing_options=failing_options)
    )
    member = make_gate_turn_member(
        request_id,
        gate.bundle_path,
        turn=turn,
        creator_meta=creator_meta,
        prev_artifacts_timestamp=CREATOR_TS,
    )
    return gate.bundle_path, Path(member)


def _answer_and_settle(bundle: Path, member: Path, option: str) -> Any:
    execute_gate_selection(bundle, [option], {}, source="test")
    return settle_gate_turn(_record(member), gate_state="answered", reason="answered")


def _record(member: Path) -> Any:
    record = read_gate_turn_marker(PROJECT, str(member))
    assert record is not None
    return record


def _ours() -> list[Any]:
    return [n for n in load_notifications() if n.sender == NOTIFICATION_SENDER]


def _status(member: Path) -> str | None:
    found = latest_commit_expectation_record(member)
    return None if found is None else found[1].status.status


def test_gate_member_inherits_the_creators_stamp(gate_home: Path) -> None:
    _bundle, member = _gate("inherit-stamp")
    meta = json.loads((member / "agent_meta.json").read_text())
    stamp = meta["commit_expectation"]
    assert stamp["assignment_id"] == ASSIGNMENT
    assert stamp["inherited_from"] == "lane--0"
    assert meta["role_suffix"] == "--gate"


def test_answered_branch_without_follow_up_settles_unexplained_once(
    gate_home: Path, notes: list[tuple[str, str, str]], launches: list[str]
) -> None:
    bundle, member = _gate("no-follow-up")

    settled = _answer_and_settle(bundle, member, "reject")

    assert settled.gate_state == "answered" and launches == []
    record = read_commit_expectation_record(member)
    assert record is not None
    assert record.status.status == "unexplained" and record.status.loud
    assert record.status.cause_code == "dead_chain"
    assert record.status.cause == "ended at --gate answered reject (no follow-up)"
    assert record.terminal == "dead_chain"
    assert len(_ours()) == 1
    assert [text for _p, _b, text in notes] == [
        "NO COMMIT (unexplained): ended at --gate answered reject (no follow-up) "
        "(agent lane--gate)"
    ]

    # Replaying the settle never re-settles, re-notifies, or re-notes.
    before = (member / COMMIT_EXPECTATION_STATUS_FILENAME).read_text()
    settle_gate_turn(_record(member), gate_state="answered", reason="replay")
    assert (member / COMMIT_EXPECTATION_STATUS_FILENAME).read_text() == before
    assert len(_ours()) == 1 and len(notes) == 1


def test_timeout_without_a_declared_branch_ends_the_chain(
    gate_home: Path, notes: list[tuple[str, str, str]], launches: list[str]
) -> None:
    _bundle, member = _gate("timeout", turn=DEFAULT_TURN)

    settle_gate_turn(_record(member), gate_state="timeout", reason="timed out")

    record = read_commit_expectation_record(member)
    assert record is not None and record.status.status == "unexplained"
    assert record.status.cause == "ended at --gate timeout (no follow-up)"
    assert launches == [] and len(_ours()) == 1 and len(notes) == 1


def test_launched_follow_up_stays_pending_until_the_successor_settles(
    gate_home: Path, notes: list[tuple[str, str, str]], launches: list[str]
) -> None:
    bundle, member = _gate("follow-up")

    _answer_and_settle(bundle, member, "cleanup")

    assert launches == ["answered"]
    assert _status(member) == "pending"
    meta = json.loads((member / "agent_meta.json").read_text())
    successor = canonical_agent_artifact_path(PROJECT, "ace-run", "20991231000000")
    successor.mkdir(parents=True)
    (successor / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": "lane--1",
                "parent_timestamp": member.name,
                "commit_expectation": {
                    **meta["commit_expectation"],
                    "inherited_from": meta["name"],
                },
            }
        )
    )
    (successor / "commit_results.json").write_text(
        json.dumps(
            [
                {
                    "method": "create_commit",
                    "run_id": "run",
                    "cwd": "/repo",
                    "result": SHA,
                    "commit_sha": SHA,
                    "pushed": True,
                }
            ]
        )
    )

    status = settle_agent_turn_commit_expectation(
        str(successor), loop_outcome="completed"
    )

    assert status is not None and status.status == "met"
    assert _status(member) == "met"
    assert _ours() == [] and notes == []


def test_declared_failed_branch_launch_keeps_the_assignment_pending(
    gate_home: Path, notes: list[tuple[str, str, str]], launches: list[str]
) -> None:
    bundle, member = _gate(
        "failed-branch", turn=FAILED_BRANCH_TURN, failing_options=("cleanup",)
    )
    with pytest.raises(GateError):
        execute_gate_selection(bundle, ["cleanup"], {}, source="test")

    settled = settle_accepted_failed_branch(_record(member))

    assert settled is not None and settled.gate_state == "failed"
    assert launches == ["failed"]
    assert _status(member) == "pending"
    assert _ours() == [] and notes == []


def test_commit_before_gating_then_rejected_is_met_and_quiet(
    gate_home: Path, notes: list[tuple[str, str, str]], launches: list[str]
) -> None:
    bundle, member = _gate("committed-then-rejected", committed=True)

    _answer_and_settle(bundle, member, "reject")

    record = read_commit_expectation_record(member)
    assert record is not None
    assert record.status.status == "met" and not record.status.loud
    assert _ours() == [] and notes == []


def test_live_creator_settles_through_its_own_finalize(
    gate_home: Path, launches: list[str]
) -> None:
    bundle, member = _gate("creator-live")
    execute_gate_selection(bundle, ["reject"], {}, source="test")

    settle_gate_turn(
        _record(member), gate_state="answered", reason="auto", creator_live=True
    )

    assert not (member / COMMIT_EXPECTATION_STATUS_FILENAME).exists()


def test_unstamped_gate_writes_no_record(
    gate_home: Path, notes: list[tuple[str, str, str]], launches: list[str]
) -> None:
    bundle, member = _gate("unstamped", stamped=False)

    _answer_and_settle(bundle, member, "reject")

    assert not (member / COMMIT_EXPECTATION_STATUS_FILENAME).exists()
    assert _ours() == [] and notes == []


def test_gate_hook_never_raises(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(settlement, "settle_gate_turn_commit_expectation", _boom)
    settle_gate_commit_expectation(str(tmp_path))


@pytest.mark.parametrize(
    ("meta", "terminal", "cause"),
    [
        ({"gate_followup_outcome": "launched"}, "handoff_pending", None),
        ({"gate_followup_outcome": "launched-degraded"}, "handoff_pending", None),
        (
            {"gate_state": "answered", "gate_followup_outcome": "suppressed"},
            "handoff_pending",
            None,
        ),
        (
            {"gate_state": "answered", "gate_next_action": "go"},
            "handoff_pending",
            None,
        ),
        (
            {
                "role_suffix": "--gate",
                "gate_state": "answered",
                "gate_selected_option_ids": ["reject"],
            },
            "dead_chain",
            "--gate answered reject (no follow-up)",
        ),
        (
            {
                "gate_state": "answered",
                "gate_next_action": "go",
                "gate_followup_outcome": "failed",
            },
            "dead_chain",
            "--gate answered (follow-up not launched)",
        ),
        (
            {
                "role_suffix": "--q",
                "gate_state": "timeout",
                "gate_followup_outcome": "not-launchable",
            },
            "dead_chain",
            "--q timeout (follow-up not launched)",
        ),
        (
            {"gate_state": "stopped", "gate_followup_outcome": "suppressed"},
            "dead_chain",
            "--gate stopped",
        ),
        (
            {"gate_state": "lost", "gate_followup_outcome": "not-launchable"},
            "dead_chain",
            "--gate lost",
        ),
        ({"gate_state": "stopped"}, "dead_chain", "--gate stopped (no follow-up)"),
    ],
)
def test_gate_terminal_classification(
    meta: dict[str, Any], terminal: str, cause: str | None
) -> None:
    assert member_turns._gate_terminal(meta) == (terminal, cause)


def test_hijacked_gate_ends_the_chain() -> None:
    meta = {"role_suffix": "--gate-0", "gate_followup_outcome": "suppressed"}
    assert member_turns._gate_terminal(meta, hijacked=True) == (
        "dead_chain",
        "--gate-0 hijacked",
    )
