"""Loaded commit-expectation views for the Agents-row chip and detail line."""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sase.ace.tui.models import agent_commit_expectation as view_module
from sase.ace.tui.models._loader_memos import agent_loader_memos
from sase.ace.tui.models._loaders._meta_enrichment_filesystem_impl import (
    enrich_agent_from_meta,
)
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_commit_expectation import (
    COMMIT_EXPECTATION_LOUD_STYLE,
    COMMIT_EXPECTATION_QUIET_STYLE,
    AgentCommitExpectation,
    load_agent_commit_expectation,
    row_commit_expectation,
)
from sase.feature_flags import override_flags
from sase.finalizers.commit_expectation_core import project_session_commit_status
from sase.finalizers.commit_expectation_settlement import (
    COMMIT_EXPECTATION_STATUS_FILENAME,
)

ASSIGNMENT = "a" * 32
DETAIL = "the fix already landed in commit abc123 yesterday"
STAMP = {
    "mode": "required",
    "source": "tag:work_phase_bead",
    "assignment_id": ASSIGNMENT,
    "inherited_from": None,
}


def _write_record(turn: Path, **facts: Any) -> None:
    status = project_session_commit_status(
        {"schema_version": 1, "mode": "required", **facts}
    )
    record = dict(status.wire)
    record["settlement"] = {
        "schema_version": 1,
        "assignment_id": ASSIGNMENT,
        "project": "proj",
        "terminal": facts.get("terminal", "settled"),
        "settled_at": "2026-12-15T12:00:00Z",
        "turn_artifacts_dirs": [str(turn)],
    }
    turn.mkdir(parents=True, exist_ok=True)
    (turn / COMMIT_EXPECTATION_STATUS_FILENAME).write_text(
        json.dumps(record), encoding="utf-8"
    )


def _view(status: str, **overrides: Any) -> AgentCommitExpectation:
    fields: dict[str, Any] = {
        "status": status,
        "loud": False,
        "summary": f"summary for {status}",
    }
    fields.update(overrides)
    return AgentCommitExpectation(**fields)


def _turn_agent(
    name: str,
    *,
    status: str = "DONE",
    offset: int = 0,
    role: str | None = None,
) -> Agent:
    started = datetime(2026, 12, 15, 10, 0, 0) + timedelta(minutes=offset)
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name="commit-session",
        project_file="/tmp/proj.sase",
        status=status,
        start_time=started,
        stop_time=None if status == "RUNNING" else started + timedelta(minutes=1),
        agent_name=name,
        agent_session="alpha",
        agent_session_role=role,
        raw_suffix=started.strftime("%Y%m%d%H%M%S"),
    )


def _session(*turn_views: AgentCommitExpectation | None) -> tuple[Agent, list[Agent]]:
    root = _turn_agent("alpha", role="root")
    root.commit_expectation = turn_views[0]
    members: list[Agent] = []
    for index, view in enumerate(turn_views[1:], start=1):
        member = _turn_agent(f"alpha--{index}", offset=index)
        member.commit_expectation = view
        member.agent_session_container = root
        members.append(member)
    root.followup_agents = members
    return root, members


def test_loader_reads_settled_record_with_flag_on(tmp_path: Path) -> None:
    _write_record(tmp_path, no_commit_reason=f"blocked: {DETAIL}")
    with override_flags(expected_commit_policy=True):
        view = load_agent_commit_expectation(str(tmp_path))
    assert view is not None
    assert view.status == "explained"
    assert view.reason_kind == "blocked"
    assert view.loud is True
    assert view.assignment_id == ASSIGNMENT
    assert view.chip_label == "⊘ no commit: blocked"
    assert view.style == COMMIT_EXPECTATION_LOUD_STYLE
    assert view.detail_line == f"⊘ NO COMMIT (blocked): {DETAIL}"


def test_loader_ignores_records_with_flag_off(tmp_path: Path) -> None:
    _write_record(tmp_path)
    with override_flags(expected_commit_policy=False):
        assert load_agent_commit_expectation(str(tmp_path)) is None


def test_loader_returns_none_for_missing_or_malformed_records(tmp_path: Path) -> None:
    with override_flags(expected_commit_policy=True):
        assert load_agent_commit_expectation(None) is None
        assert load_agent_commit_expectation(str(tmp_path)) is None
        (tmp_path / COMMIT_EXPECTATION_STATUS_FILENAME).write_text("{not json")
        assert load_agent_commit_expectation(str(tmp_path)) is None


def test_loader_memoizes_reads_and_flag_per_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reads: list[str] = []
    flag_calls: list[None] = []
    monkeypatch.setattr(
        "sase.finalizers.commit_expectation_settlement.read_commit_expectation_record",
        lambda artifacts_dir: reads.append(str(artifacts_dir)),
    )
    monkeypatch.setattr(
        "sase.axe.commit_expectation_stamp.commit_expectation_policy_enabled",
        lambda: flag_calls.append(None) or True,
    )

    with agent_loader_memos():
        load_agent_commit_expectation("/artifacts/a")
        load_agent_commit_expectation("/artifacts/a")
        load_agent_commit_expectation("/artifacts/b")

    assert reads == ["/artifacts/a", "/artifacts/b"]
    assert flag_calls == [None]


@pytest.mark.parametrize("policy", [True, False])
def test_filesystem_enrichment_reads_records_only_for_stamped_turns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: bool
) -> None:
    stamped = tmp_path / "stamped"
    unstamped = tmp_path / "unstamped"
    _write_record(stamped)
    _write_record(unstamped)
    (stamped / "agent_meta.json").write_text(
        json.dumps({"name": "coder", "commit_expectation": STAMP})
    )
    (unstamped / "agent_meta.json").write_text(json.dumps({"name": "lander"}))
    reads: list[str] = []
    original = view_module.load_agent_commit_expectation
    monkeypatch.setattr(
        view_module,
        "load_agent_commit_expectation",
        lambda artifacts_dir: (
            reads.append(str(artifacts_dir)) or original(artifacts_dir)
        ),
    )

    with override_flags(expected_commit_policy=policy):
        stamped_agent = _turn_agent("coder")
        enrich_agent_from_meta(stamped_agent, str(stamped))
        unstamped_agent = _turn_agent("lander")
        enrich_agent_from_meta(unstamped_agent, str(unstamped))

    assert reads == [str(stamped)]
    assert unstamped_agent.commit_expectation is None
    if policy:
        assert stamped_agent.commit_expectation is not None
        assert stamped_agent.commit_expectation.status == "unexplained"
    else:
        assert stamped_agent.commit_expectation is None


@pytest.mark.parametrize(
    ("view", "label", "style"),
    [
        (
            _view("unexplained", loud=True, cause="ended at --mon stopped"),
            "⊘ no commit: unexplained",
            COMMIT_EXPECTATION_LOUD_STYLE,
        ),
        (
            _view("explained", loud=True, reason_kind="incomplete"),
            "⊘ no commit: incomplete",
            COMMIT_EXPECTATION_LOUD_STYLE,
        ),
        (
            _view("explained", reason_kind="already_done"),
            "⊘ no commit: already done",
            COMMIT_EXPECTATION_QUIET_STYLE,
        ),
        (
            _view("explained", reason_kind="no_change_needed"),
            "⊘ no commit: no change",
            COMMIT_EXPECTATION_QUIET_STYLE,
        ),
        (
            _view("explained", reason_kind="non_repository_work"),
            "⊘ no commit: non-repo",
            COMMIT_EXPECTATION_QUIET_STYLE,
        ),
        (
            _view("optional_none"),
            "⊘ no commit: optional",
            COMMIT_EXPECTATION_QUIET_STYLE,
        ),
    ],
)
def test_chip_labels_and_loudness(
    view: AgentCommitExpectation, label: str, style: str
) -> None:
    assert view.chip_label == label
    assert view.style == style
    assert view.detail_line == f"⊘ {view.summary}"


@pytest.mark.parametrize("status", ["met", "pending", "not_expected"])
def test_quiet_statuses_render_nothing(status: str) -> None:
    view = _view(status)
    assert view.chip_label is None
    assert view.detail_line is None


def test_unavailable_shows_only_the_detail_line() -> None:
    view = _view("unavailable", summary="", error="commit_results.json unreadable")
    assert view.chip_label is None
    assert view.detail_line == (
        "⊘ commit expectation unavailable: commit_results.json unreadable"
    )
    assert view.style == COMMIT_EXPECTATION_QUIET_STYLE


def test_detail_line_appends_adjudication_warnings() -> None:
    view = _view(
        "explained",
        reason_kind="already_done",
        summary=f"NO COMMIT (already_done): {DETAIL}",
        warnings=("assigned bead sase-1.2 is still open",),
    )
    assert view.detail_line == (
        f"⊘ NO COMMIT (already_done): {DETAIL} · assigned bead sase-1.2 is still open"
    )


def test_session_row_presents_the_newest_settled_turn() -> None:
    pending = _view("pending")
    unexplained = _view("unexplained", loud=True)
    root, _members = _session(pending, None, unexplained)
    assert root.is_agent_session_container_row
    assert row_commit_expectation(root) is unexplained


def test_session_row_successor_verdict_replaces_the_handoff_pending() -> None:
    root, _members = _session(_view("pending"), _view("met"))
    view = row_commit_expectation(root)
    assert view is not None and view.status == "met"
    assert view.chip_label is None


def test_session_row_hides_old_verdict_while_a_newer_turn_runs() -> None:
    root, members = _session(_view("unexplained", loud=True), None)
    members[0].status = "RUNNING"
    members[0].stop_time = None
    assert row_commit_expectation(root) is None


def test_plain_rows_present_their_own_record() -> None:
    agent = _turn_agent("solo")
    assert row_commit_expectation(agent) is None
    agent.commit_expectation = _view("optional_none")
    assert row_commit_expectation(agent) is agent.commit_expectation
