"""Wrapping terminal-dir stat batch on the countdown-tick in-flight poll."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest

from sase.ace.tui.actions.agents import _loading_refresh_polling as polling
from sase.ace.tui.actions.agents import _loading_refresh_terminal_poll as terminal_poll
from sase.ace.tui.actions.agents._loading_refresh import AgentLoadingRefreshMixin


@dataclass
class _FakeAgent:
    identity_key: str
    artifacts_dir: str | None
    status: str = "DONE"
    start_time: datetime | None = None
    raw_suffix: str | None = None
    stop_time: datetime | None = datetime(2026, 11, 22, 9, 0, 0)
    agent_session_container: Any = None
    resolve_calls: list[str] = field(default_factory=list)

    @property
    def identity(self) -> tuple[str, str, str | None]:
        return ("CLAUDE", self.identity_key, None)

    def get_artifacts_dir(self) -> str | None:
        self.resolve_calls.append(self.identity_key)
        return self.artifacts_dir


class _PollApp(AgentLoadingRefreshMixin):
    def __init__(self) -> None:
        self._agents = []  # type: ignore[assignment]
        self._agents_with_children = []  # type: ignore[assignment]
        self.current_idx = 0
        self._inflight_poll_marker_cache = {}
        self._inflight_poll_scheduled = False
        self._terminal_poll_candidate_memo = None
        self._agents_loading = False
        self._agents_refresh_pending = False
        self._agents_refresh_scheduled = False
        self._agents_artifact_delta_scheduled = None
        self._agents_artifact_delta_pending = None
        self._agents_refresh_debounce_armed = False
        self._scheduled: list[Any] = []
        self.polled: list[tuple[Any, ...]] = []

    def _spawn_inflight_agent_transition_poll_task(
        self,
        candidates: tuple[Any, ...],
    ) -> None:
        self.polled.append(candidates)
        results = polling._collect_inflight_poll_results(candidates)
        self._apply_inflight_agent_transition_poll_results(
            results,
            {cache_key for cache_key, _, _ in candidates},
        )
        self._inflight_poll_scheduled = False

    def _schedule_agent_artifact_delta_refresh(
        self,
        artifact_dirs: list[Path],
        *,
        source: str = "unknown",
        on_complete: Callable[[], None] | None = None,
        deleted_artifact_dirs: list[Path] | None = None,
    ) -> None:
        del on_complete, deleted_artifact_dirs
        self._scheduled.append((tuple(artifact_dirs), source))


def _done_agent(tmp_path: Path, key: str) -> _FakeAgent:
    artifacts_dir = tmp_path / key
    artifacts_dir.mkdir()
    (artifacts_dir / "done.json").write_text('{"outcome": "completed"}')
    return _FakeAgent(
        identity_key=key,
        artifacts_dir=str(artifacts_dir),
        raw_suffix=key,
    )


def _polled_dirs(candidates: tuple[Any, ...]) -> list[Path]:
    return [candidate[2] for candidate in candidates]


def test_rotation_starts_at_selection_and_wraps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(terminal_poll, "TERMINAL_POLL_BATCH_SIZE", 2)
    app = _PollApp()
    agents = [_done_agent(tmp_path, f"done-{index}") for index in range(5)]
    app._agents = agents  # type: ignore[assignment]
    app.current_idx = 2

    app._poll_starting_agent_transitions()
    app._poll_starting_agent_transitions()
    app._poll_starting_agent_transitions()

    assert [_polled_dirs(batch) for batch in app.polled] == [
        [Path(agents[2].artifacts_dir), Path(agents[3].artifacts_dir)],
        [Path(agents[4].artifacts_dir), Path(agents[0].artifacts_dir)],
        [Path(agents[1].artifacts_dir), Path(agents[2].artifacts_dir)],
    ]
    assert app._scheduled == []


def test_rotation_includes_session_ancestors_of_visible_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(terminal_poll, "TERMINAL_POLL_BATCH_SIZE", 8)
    parent = _done_agent(tmp_path, "session-root")
    child = _done_agent(tmp_path, "session-member")
    child.agent_session_container = parent
    app = _PollApp()
    app._agents = [child]  # type: ignore[assignment]
    app.current_idx = 0

    app._poll_starting_agent_transitions()

    assert _polled_dirs(app.polled[0]) == [
        Path(child.artifacts_dir),
        Path(parent.artifacts_dir),
    ]


def test_terminal_batch_size_caps_stats_per_tick(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(terminal_poll, "TERMINAL_POLL_BATCH_SIZE", 2)
    app = _PollApp()
    agents = [_done_agent(tmp_path, f"done-{index}") for index in range(5)]
    app._agents = agents  # type: ignore[assignment]
    stat_paths: list[Path] = []
    original_marker_signature = polling._marker_signature

    def _counting_marker_signature(path: Path) -> tuple[int, int] | None:
        stat_paths.append(path)
        return original_marker_signature(path)

    monkeypatch.setattr(polling, "_marker_signature", _counting_marker_signature)

    app._poll_starting_agent_transitions()

    assert len({path.parent for path in stat_paths}) == 2
    assert len(stat_paths) == 2 * len(polling._INFLIGHT_POLL_MARKERS)


def test_terminal_marker_change_schedules_exact_delta(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(terminal_poll, "TERMINAL_POLL_BATCH_SIZE", 2)
    app = _PollApp()
    first = _done_agent(tmp_path, "done-a")
    second = _done_agent(tmp_path, "done-b")
    third = _done_agent(tmp_path, "done-c")
    app._agents = [first, second, third]  # type: ignore[assignment]
    app.current_idx = 0

    app._poll_starting_agent_transitions()
    assert app._scheduled == []

    done_path = Path(first.artifacts_dir) / "done.json"
    done_path.write_text('{"outcome": "failed"}')

    app._poll_starting_agent_transitions()

    assert app._scheduled == [
        ((Path(first.artifacts_dir),), polling.INFLIGHT_POLL_SOURCE)
    ]


def test_terminal_poll_cache_survives_rotation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(terminal_poll, "TERMINAL_POLL_BATCH_SIZE", 2)
    app = _PollApp()
    agents = [_done_agent(tmp_path, f"done-{index}") for index in range(3)]
    app._agents = agents  # type: ignore[assignment]

    app._poll_starting_agent_transitions()
    assert app._scheduled == []

    done_path = Path(agents[0].artifacts_dir) / "done.json"
    done_path.write_text('{"outcome": "failed"}')
    app._poll_starting_agent_transitions()

    assert app._scheduled == [
        ((Path(agents[0].artifacts_dir),), polling.INFLIGHT_POLL_SOURCE)
    ]


def test_quiet_terminal_ticks_do_not_reload(tmp_path: Path) -> None:
    app = _PollApp()
    app._agents = [_done_agent(tmp_path, "done-a")]  # type: ignore[assignment]

    for _ in range(5):
        app._poll_starting_agent_transitions()

    assert app._scheduled == []
    assert len(app.polled) == 5
