"""Roster-driven live inotify coverage after an agents load."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sase.ace.tui.actions.agents._live_watch_coverage import (
    TERMINAL_WATCH_GRACE,
    _row_needs_live_watch,
)
from sase.ace.tui.actions.agents._loading_apply import AgentLoadingApplyMixin
from sase.agent.status_buckets import PENDING_PLAN_REVIEW_STATUSES
from sase.ace.tui.actions.agents._loading_compute import (
    PreparedApplyBoundary,
    PreparedApplyData,
    PreparedApplySelectionInputs,
    PreparedFoldFiltering,
)
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_runner_slots import RunnerCapacitySnapshot


class _FakeWatcher:
    def __init__(self) -> None:
        self.ensure_calls: list[list[Path]] = []
        self.prune_calls: list[list[Path]] = []

    def ensure_watches(self, paths: Any) -> int:
        installed = [Path(path) for path in paths]
        self.ensure_calls.append(installed)
        return len(installed)

    def prune_agent_dir_watches(self, paths: Any) -> int:
        pruned = [Path(path) for path in paths]
        self.prune_calls.append(pruned)
        return len(pruned)


class _ApplyHarness(AgentLoadingApplyMixin):
    def __init__(self, watcher: _FakeWatcher | None) -> None:
        self.current_tab = "patches"
        self.current_idx = 0
        self.hide_non_run_agents = False
        self._agents: list[Agent] = []
        self._agents_with_children: list[Agent] = []
        self._agents_last_idx = 0
        self._agents_last_identity = None
        self._has_always_visible = False
        self._hidden_count = 0
        self._hideable_agents: list[Agent] = []
        self._dismissed_agents: set[tuple[AgentType, str, str | None]] = set()
        self._dismissed_agent_objects: list[Agent] = []
        self._revived_agent_raw_suffixes: set[str] = set()
        self._agents_first_load_done = True
        self._agents_seen_complete_history = False
        self._agents_history_reconcile_pending = False
        self._agents_history_reconcile_armed_mono = 0.0
        self._agent_load_state = None
        self._agents_index_repair_notice_key = None
        self._agent_search_query = ""
        self._agent_query_cache = None
        self._agent_status_overrides: dict[object, object] = {}
        self._agents_refresh_active_source = "test"
        self._agents_repro_capture = None
        self._fs_watcher = watcher
        self.finalize_calls = 0

    def _finalize_agent_list(self, *args: object, **kwargs: object) -> None:
        del args, kwargs
        self.finalize_calls += 1

    def _schedule_artifact_index_maintenance(self, **kwargs: object) -> None:
        del kwargs

    def _schedule_live_hint_refresh(self, *, source: str = "unknown") -> None:
        del source

    def _schedule_bead_confirmation_warmup(self, *, source: str = "unknown") -> None:
        del source

    def _schedule_diff_badge_classification(self, *, source: str = "unknown") -> None:
        del source


def _agent(
    cl_name: str,
    raw_suffix: str,
    artifacts_dir: Path,
    *,
    status: str,
    start_time: datetime | None = None,
) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=cl_name,
        project_file="/tmp/test.sase",
        status=status,
        start_time=start_time or datetime(2026, 8, 28, 14, 0, 0),
        raw_suffix=raw_suffix,
        artifacts_dir=str(artifacts_dir),
    )


def _apply(app: _ApplyHarness, agents: list[Agent]) -> None:
    prep = PreparedApplyData(
        filtered_agents=list(agents),
        has_always_visible=False,
        hidden_count=0,
        hideable_agents=list(agents),
        dismissed_agent_objects=[],
    )
    boundary = PreparedApplyBoundary(
        prep=prep,
        fold=PreparedFoldFiltering(
            unfiltered_agents=list(agents),
            visible_agents=list(agents),
            fold_counts={},
            local_unfiltered_agents=list(agents),
            local_visible_agents=list(agents),
        ),
        selection=PreparedApplySelectionInputs(
            on_agents_tab=False,
            selected_identity=None,
            prior_visual_row=None,
        ),
        runner_capacity=RunnerCapacitySnapshot(),
        finalize=None,
    )
    app._apply_loaded_agents_prepared_inner(
        prep,
        on_agents_tab=False,
        selected_identity=None,
        persist_dismissed_changes=False,
        incomplete_merge_already_applied=True,
        precomputed_boundary=boundary,
        precomputed_fold_levels=None,
    )


def test_apply_ensures_watch_for_in_flight_dir_created_before_watcher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live_dir = tmp_path / "20260828135111"
    live_dir.mkdir()
    monkeypatch.setattr(
        "sase.ace.tui.models.artifact_files.get_artifacts_dir",
        lambda agent: agent.artifacts_dir,
    )
    watcher = _FakeWatcher()
    app = _ApplyHarness(watcher)
    live = _agent("0fn--code", live_dir.name, live_dir, status="RUNNING")

    _apply(app, [live])

    assert watcher.ensure_calls == [[live_dir]]
    assert watcher.prune_calls == []


def test_apply_prunes_watch_when_loaded_row_is_terminal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    done_dir = tmp_path / "20260828140403"
    done_dir.mkdir()
    monkeypatch.setattr(
        "sase.ace.tui.models.artifact_files.get_artifacts_dir",
        lambda agent: agent.artifacts_dir,
    )
    watcher = _FakeWatcher()
    app = _ApplyHarness(watcher)
    done = _agent("0fn--code", done_dir.name, done_dir, status="DONE")

    _apply(app, [done])

    assert watcher.ensure_calls == []
    assert watcher.prune_calls == [[done_dir]]


def test_apply_skips_watch_coverage_without_fs_watcher(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    live_dir = tmp_path / "20260828135111"
    live_dir.mkdir()
    monkeypatch.setattr(
        "sase.ace.tui.models.artifact_files.get_artifacts_dir",
        lambda agent: agent.artifacts_dir,
    )
    app = _ApplyHarness(None)
    live = _agent("0fn--code", live_dir.name, live_dir, status="RUNNING")

    _apply(app, [live])

    assert app._agents_with_children == [live]


def test_apply_keeps_watch_for_pending_gate_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pending_dir = tmp_path / "20260918010101"
    pending_dir.mkdir()
    monkeypatch.setattr(
        "sase.ace.tui.models.artifact_files.get_artifacts_dir",
        lambda agent: agent.artifacts_dir,
    )
    watcher = _FakeWatcher()
    app = _ApplyHarness(watcher)
    pending = replace(
        _agent("0pt--gate", pending_dir.name, pending_dir, status="GATE"),
        agent_session_role="gate",
        gate_id="gate-pending-1",
        gate_state="pending",
        stop_time=None,
    )
    assert pending.is_gate

    _apply(app, [pending])

    assert watcher.ensure_calls == [[pending_dir]]
    assert watcher.prune_calls == []

    settled_dir = tmp_path / "20260918010202"
    settled_dir.mkdir()
    settled_watcher = _FakeWatcher()
    settled_app = _ApplyHarness(settled_watcher)
    settled = replace(
        _agent("0pt--gate", settled_dir.name, settled_dir, status="GATE"),
        agent_session_role="gate",
        gate_id="gate-settled-1",
        gate_state="answered",
        stop_time=datetime(2026, 9, 18, 13, 0, 0),
    )

    _apply(settled_app, [settled])

    assert settled_watcher.ensure_calls == []
    assert settled_watcher.prune_calls == [[settled_dir]]


def test_apply_caps_live_watches_newest_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._live_watch_coverage.MAX_LIVE_AGENT_WATCHES",
        1,
    )
    monkeypatch.setattr(
        "sase.ace.tui.models.artifact_files.get_artifacts_dir",
        lambda agent: agent.artifacts_dir,
    )
    older_dir = tmp_path / "20260828120000"
    newer_dir = tmp_path / "20260828140403"
    older_dir.mkdir()
    newer_dir.mkdir()
    watcher = _FakeWatcher()
    app = _ApplyHarness(watcher)
    older = _agent(
        "older",
        older_dir.name,
        older_dir,
        status="RUNNING",
        start_time=datetime(2026, 8, 28, 12, 0, 0),
    )
    newer = _agent(
        "newer",
        newer_dir.name,
        newer_dir,
        status="RUNNING",
        start_time=datetime(2026, 8, 28, 14, 4, 3),
    )

    _apply(app, [older, newer])

    assert watcher.ensure_calls == [[newer_dir]]


@pytest.mark.parametrize(
    "status",
    [
        "WAITING",
        "QUEUED",
        "QUESTION",
        "STARTING",
        *PENDING_PLAN_REVIEW_STATUSES,
    ],
)
def test_predicate_keeps_live_file_refresh_and_starting_statuses(status: str) -> None:
    agent = _agent(
        "live-status",
        "20260828140403",
        Path("/tmp/unused"),
        status=status,
    )
    assert _row_needs_live_watch(agent, now=datetime(2026, 12, 21, 12, 0, 0))


def test_predicate_keeps_unsettled_gate_row() -> None:
    pending = replace(
        _agent("0pt--gate", "20260918010101", Path("/tmp/unused"), status="GATE"),
        agent_session_role="gate",
        gate_id="gate-pending-1",
        gate_state="pending",
        stop_time=None,
    )
    assert pending.is_gate
    assert _row_needs_live_watch(pending, now=datetime(2026, 12, 21, 12, 0, 0))


def test_predicate_keeps_terminal_row_during_grace_and_prunes_after() -> None:
    now = datetime(2026, 12, 21, 12, 0, 0)
    during = _agent(
        "recent-done",
        "20261221115100",
        Path("/tmp/unused"),
        status="DONE",
    )
    during.stop_time = now - TERMINAL_WATCH_GRACE + timedelta(seconds=1)
    after = _agent(
        "old-done",
        "20261221114000",
        Path("/tmp/unused"),
        status="DONE",
    )
    after.stop_time = now - TERMINAL_WATCH_GRACE - timedelta(seconds=1)

    assert _row_needs_live_watch(during, now=now)
    assert not _row_needs_live_watch(after, now=now)


def test_apply_keeps_watch_for_waiting_question_and_plan_review(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.ace.tui.models.artifact_files.get_artifacts_dir",
        lambda agent: agent.artifacts_dir,
    )
    statuses = ("WAITING", "QUEUED", "QUESTION", "PLAN")
    dirs = []
    agents = []
    for status in statuses:
        artifact_dir = tmp_path / status.lower()
        artifact_dir.mkdir()
        dirs.append(artifact_dir)
        agents.append(
            _agent(status.lower(), artifact_dir.name, artifact_dir, status=status)
        )
    watcher = _FakeWatcher()
    app = _ApplyHarness(watcher)

    _apply(app, agents)

    assert len(watcher.ensure_calls) == 1
    assert set(watcher.ensure_calls[0]) == set(dirs)
    assert watcher.prune_calls == []


def test_apply_keeps_terminal_watch_during_grace_and_prunes_after(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(2026, 12, 21, 12, 0, 0)
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._live_watch_coverage.local_now",
        lambda: now,
    )
    monkeypatch.setattr(
        "sase.ace.tui.models.artifact_files.get_artifacts_dir",
        lambda agent: agent.artifacts_dir,
    )
    recent_dir = tmp_path / "recent-done"
    old_dir = tmp_path / "old-done"
    recent_dir.mkdir()
    old_dir.mkdir()
    recent = _agent("recent", recent_dir.name, recent_dir, status="DONE")
    recent.stop_time = now - timedelta(minutes=9)
    old = _agent("old", old_dir.name, old_dir, status="DONE")
    old.stop_time = now - timedelta(minutes=11)

    recent_watcher = _FakeWatcher()
    _apply(_ApplyHarness(recent_watcher), [recent])
    assert recent_watcher.ensure_calls == [[recent_dir]]
    assert recent_watcher.prune_calls == []

    old_watcher = _FakeWatcher()
    _apply(_ApplyHarness(old_watcher), [old])
    assert old_watcher.ensure_calls == []
    assert old_watcher.prune_calls == [[old_dir]]


def test_apply_caps_live_watches_in_flight_before_waiting(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._live_watch_coverage.MAX_LIVE_AGENT_WATCHES",
        1,
    )
    monkeypatch.setattr(
        "sase.ace.tui.models.artifact_files.get_artifacts_dir",
        lambda agent: agent.artifacts_dir,
    )
    waiting_dir = tmp_path / "20260828140403"
    running_dir = tmp_path / "20260828120000"
    waiting_dir.mkdir()
    running_dir.mkdir()
    watcher = _FakeWatcher()
    app = _ApplyHarness(watcher)
    waiting = _agent(
        "waiting",
        waiting_dir.name,
        waiting_dir,
        status="WAITING",
        start_time=datetime(2026, 8, 28, 14, 4, 3),
    )
    running = _agent(
        "running",
        running_dir.name,
        running_dir,
        status="RUNNING",
        start_time=datetime(2026, 8, 28, 12, 0, 0),
    )

    _apply(app, [waiting, running])

    assert watcher.ensure_calls == [[running_dir]]
