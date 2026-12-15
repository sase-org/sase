"""Commit-expectation publication: one notification and one bead note per assignment."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from sase.core.agent_artifact_paths import canonical_agent_artifact_path
from sase.feature_flags import override_flags
from sase.finalizers import commit_expectation_publish as publish
from sase.finalizers.commit_expectation_publish import (
    BEAD_NOTE_CHANNEL,
    NOTIFICATION_CHANNEL,
    NOTIFICATION_SENDER,
    publish_commit_expectation_outcome,
)
from sase.finalizers.commit_expectation_settlement import (
    COMMIT_EXPECTATION_LEDGER_DIRNAME,
    _settle_commit_expectation,
    claim_commit_expectation_publication,
    latest_commit_expectation_record,
    read_commit_expectation_record,
)
from sase.notifications.store import load_notifications

PROJECT = "proj"
ASSIGNMENT = "d" * 32
SHA = "e" * 40
BLOCKED = "blocked: the migration needs sudo to install the system package"
ALREADY_DONE = "already_done: the fix landed in commit abc123 before this run"


@pytest.fixture
def policy_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("SASE_SDD_BEADS_DIR", raising=False)
    with override_flags(expected_commit_policy=True):
        yield


@pytest.fixture
def notes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str, str]]:
    written: list[tuple[str, str, str]] = []

    def _writer(project: str, bead_id: str, text: str) -> None:
        written.append((project, bead_id, text))

    monkeypatch.setattr(publish, "_append_bead_note", _writer)
    return written


def _turn(
    timestamp: str,
    tmp_path: Path,
    *,
    mode: str = "required",
    reason: str | None = None,
    markers: list[dict[str, Any]] | None = None,
    bead_id: str | None = "sase-7.2",
    assignment_id: str = ASSIGNMENT,
) -> Path:
    path = canonical_agent_artifact_path(PROJECT, "ace-run", timestamp)
    path.mkdir(parents=True)
    meta: dict[str, Any] = {
        "name": "sase-7.2",
        "cl_name": "gh_org__proj",
        "workspace_dir": str(tmp_path),
        "commit_expectation": {
            "mode": mode,
            "source": "tag:work_phase_bead",
            "assignment_id": assignment_id,
            "inherited_from": None,
        },
    }
    if bead_id is not None:
        meta["phase_bead_id"] = bead_id
    if reason is not None:
        meta["output_variables"] = {"NO_COMMIT_REASON": reason}
    (path / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if markers is not None:
        (path / "commit_results.json").write_text(json.dumps(markers), encoding="utf-8")
    return path


def _open_bead(bead_id: str, _dir: Path, _meta: Any) -> Any:
    from sase.finalizers.commit_expectation_facts import _AssignedBeadFact

    return _AssignedBeadFact(bead_id=bead_id, closed=False)


def _settle(turn: Path, **kwargs: Any) -> Any:
    kwargs.setdefault("terminal", "settled")
    kwargs.setdefault("bead_reader", _open_bead)
    return _settle_commit_expectation(turn, **kwargs)


def _ours() -> list[Any]:
    return [n for n in load_notifications() if n.sender == NOTIFICATION_SENDER]


def _ledger(assignment_id: str = ASSIGNMENT) -> dict[str, Any]:
    from sase.core.paths import sase_projects_dir

    path = (
        sase_projects_dir()
        / PROJECT
        / COMMIT_EXPECTATION_LEDGER_DIRNAME
        / f"{assignment_id}.json"
    )
    return json.loads(path.read_text(encoding="utf-8"))


def test_loud_outcome_notifies_and_notes_the_bead_once(
    policy_on: None, tmp_path: Path, notes: list[tuple[str, str, str]]
) -> None:
    turn = _turn("20261215110000", tmp_path, reason=BLOCKED)

    status = _settle(turn)

    assert status is not None and status.status == "explained" and status.loud
    [notification] = _ours()
    assert notification.notes[0] == (
        "sase-7.2: NO COMMIT (blocked): the migration needs sudo to install the "
        "system package"
    )
    assert notification.action == "JumpToAgent"
    assert notification.action_data["cl_name"] == "gh_org__proj"
    assert notification.action_data["raw_suffix"] == turn.name
    assert "commit-expectation" in notification.tags
    assert notes == [
        (
            PROJECT,
            "sase-7.2",
            "NO COMMIT (blocked): the migration needs sudo to install the system "
            "package (agent sase-7.2)",
        )
    ]
    published = _ledger()["published"]
    assert published[NOTIFICATION_CHANNEL]["delivered"] is True
    assert published[BEAD_NOTE_CHANNEL]["delivered"] is True

    # A replayed receipt, a re-settled later turn, and a direct republish of
    # the same assignment never publish again.
    publish_commit_expectation_outcome(turn)
    later = _turn("20261215110500", tmp_path)
    _settle(later)
    assert len(_ours()) == 1
    assert len(notes) == 1


def test_neutral_explanation_notes_the_bead_without_notifying(
    policy_on: None, tmp_path: Path, notes: list[tuple[str, str, str]]
) -> None:
    turn = _turn("20261215110000", tmp_path, reason=ALREADY_DONE)

    status = _settle(turn)

    assert status is not None and status.status == "explained" and not status.loud
    assert _ours() == []
    [(_project, bead_id, text)] = notes
    assert bead_id == "sase-7.2"
    assert text.startswith("NO COMMIT (already_done): the fix landed")
    # The already_done adjudication warning rides along in the note.
    assert "still open" in text


def test_unexplained_dead_chain_notifies_and_notes(
    policy_on: None, tmp_path: Path, notes: list[tuple[str, str, str]]
) -> None:
    turn = _turn("20261215110000", tmp_path)

    status = _settle(turn, terminal="dead_chain", terminal_cause="--mon stopped")

    assert status is not None and status.status == "unexplained"
    [notification] = _ours()
    assert "NO COMMIT (unexplained): ended at --mon stopped" in notification.notes[0]
    assert notes[0][2].startswith("NO COMMIT (unexplained): ended at --mon stopped")


@pytest.mark.parametrize(
    ("mode", "markers"),
    [
        ("required", [{"method": "create_commit", "commit_sha": SHA, "pushed": True}]),
        ("optional", None),
    ],
)
def test_met_and_optional_outcomes_publish_nothing(
    policy_on: None,
    tmp_path: Path,
    notes: list[tuple[str, str, str]],
    mode: str,
    markers: list[dict[str, Any]] | None,
) -> None:
    turn = _turn("20261215110000", tmp_path, mode=mode, markers=markers)

    status = _settle(turn)

    assert status is not None and status.status in ("met", "optional_none")
    assert _ours() == []
    assert notes == []


def test_pending_handoff_publishes_nothing_until_it_settles(
    policy_on: None, tmp_path: Path, notes: list[tuple[str, str, str]]
) -> None:
    turn = _turn("20261215110000", tmp_path)

    status = _settle(turn, terminal="handoff_pending")

    assert status is not None and status.status == "pending"
    assert _ours() == [] and notes == []


def test_flag_off_publishes_nothing(
    tmp_path: Path, notes: list[tuple[str, str, str]]
) -> None:
    turn = _turn("20261215110000", tmp_path, reason=BLOCKED)

    with override_flags(expected_commit_policy=False):
        assert _settle(turn) is None

    assert _ours() == [] and notes == []


def test_unassigned_session_notifies_without_a_bead_note(
    policy_on: None, tmp_path: Path, notes: list[tuple[str, str, str]]
) -> None:
    turn = _turn("20261215110000", tmp_path, bead_id=None)

    status = _settle(turn)

    assert status is not None and status.status == "unexplained"
    assert len(_ours()) == 1
    assert notes == []


def test_failed_bead_note_is_recorded_and_never_retried(
    policy_on: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _broken(_project: str, _bead_id: str, _text: str) -> None:
        raise RuntimeError("store locked")

    monkeypatch.setattr(publish, "_append_bead_note", _broken)
    turn = _turn("20261215110000", tmp_path, reason=BLOCKED)

    status = _settle(turn)

    assert status is not None and status.status == "explained"
    entry = _ledger()["published"][BEAD_NOTE_CHANNEL]
    assert entry["delivered"] is False
    assert "store locked" in entry["error"]
    calls: list[str] = []
    monkeypatch.setattr(
        publish, "_append_bead_note", lambda *_args: calls.append("again")
    )
    publish_commit_expectation_outcome(turn)
    assert calls == []


def test_claim_is_exclusive_and_survives_later_settlements(
    policy_on: None, tmp_path: Path, notes: list[tuple[str, str, str]]
) -> None:
    turn = _turn("20261215110000", tmp_path, mode="optional")
    _settle(turn)
    record = read_commit_expectation_record(turn)
    assert record is not None

    assert claim_commit_expectation_publication(record, "custom", artifacts_dir=turn)
    assert not claim_commit_expectation_publication(
        record, "custom", artifacts_dir=turn
    )
    # A later settlement rewrites the ledger; the claim must survive it.
    _settle(_turn("20261215110500", tmp_path, mode="optional"))
    assert "custom" in _ledger()["published"]


def test_latest_record_follows_the_ledger_to_the_settling_turn(
    policy_on: None, tmp_path: Path, notes: list[tuple[str, str, str]]
) -> None:
    starter = _turn("20261215110000", tmp_path)
    _settle(starter, terminal="handoff_pending")
    member = _turn("20261215110500", tmp_path, reason=BLOCKED)
    _settle(member)

    found = latest_commit_expectation_record(starter)

    assert found is not None
    record_dir, record = found
    assert record_dir == member
    assert record.status.status == "explained"
    assert latest_commit_expectation_record(tmp_path) is None
