"""The read, retry, and paint cycle behind a session's monitor and gate turns."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from threading import Event
from typing import Any

import pytest

from sase.ace.tui.actions.agents import _display_detail_projected as projected
from sase.ace.tui.actions.agents._display_detail_render import AgentDetailRenderMixin
from sase.ace.tui.models import _projected_record as projected_record
from sase.ace.tui.models import _projected_record_detail as detail_record
from sase.ace.tui.models._projected_record_load import _ProjectedSelectionDetail
from sase.ace.tui.models._session_turn_detail import (
    TurnDetail,
    TurnDetailRequest,
    turn_detail_state,
    turn_display_row,
)
from sase.ace.tui.models.agent import Agent, AgentType


def _row(suffix: str, role: str, **overrides: Any) -> Agent:
    values: dict[str, Any] = {
        "agent_type": AgentType.RUNNING,
        "cl_name": "demo",
        "project_file": "/tmp/demo/demo.sase",
        "status": "DONE",
        "start_time": datetime(2026, 12, 29, 10, 0, 0),
        "raw_suffix": f"20261229100000-{suffix}",
        "agent_name": f"demo--{suffix}",
        "agent_session": "demo",
        "agent_session_role": role,
        "role_suffix": f"--{suffix}",
        "record_shape": "list",
        "index_record_dir": f"/tmp/demo/artifacts/{suffix}",
    }
    return Agent(**(values | overrides))


def _monitor(suffix: str = "mon", **overrides: Any) -> Agent:
    return _row(
        suffix,
        "monitor",
        **({"monitor_id": f"{suffix}-id", "monitor_state": "running"} | overrides),
    )


def _session(*members: Agent) -> Agent:
    root = _row("plan", "plan", plan_chain_root=True, record_shape="full")
    root.followup_agents = list(members)
    root.runtime_children = list(members)
    return root


class _Owner(AgentDetailRenderMixin):
    """The slice of the app that the detail read and its paints use."""

    def __init__(self, selected: Agent) -> None:
        self.selected = selected
        self.current_tab = "agents"
        self.paints: list[str] = []
        self.timers: list[tuple[float, Callable[[], None]]] = []
        self.kicked = 0

    def _get_selected_agent(self) -> Agent:
        return self.selected

    def _invalidate_agent_panel_cache(self) -> None:
        pass

    def _kick_fast_lane_for_projected_row(self, agent: Agent) -> None:
        self.kicked += 1

    def set_timer(self, delay: float, callback: Callable[[], None], **_: Any) -> None:
        self.timers.append((delay, callback))

    def paint(self) -> None:
        """Run the debounced paint as ``_apply_agent_detail_update`` does."""
        if self._defer_projected_record_detail(self.selected):
            return
        self.paints.append(
            ",".join(
                turn_detail_state(turn_display_row(self.selected, member))
                for member in self.selected.followup_agents
            )
        )

    async def settle(self) -> None:
        tasks = tuple(getattr(self, "_projected_record_hydration_tasks", ()))
        await asyncio.gather(*tasks, return_exceptions=True)


@pytest.fixture(autouse=True)
def _paint_directly(monkeypatch: pytest.MonkeyPatch) -> None:
    detail_record._detail_owner.clear()
    monkeypatch.setattr(
        projected, "schedule_owned_inbox_detail_update", lambda owner: owner.paint()
    )


def _found(
    requests: tuple[TurnDetailRequest, ...], reason: str = "Wait for the backup"
) -> _ProjectedSelectionDetail:
    return _ProjectedSelectionDetail(
        turn_details=tuple(
            (request, TurnDetail((("monitor_reason", reason),))) for request in requests
        )
    )


def _patch_load(
    monkeypatch: pytest.MonkeyPatch, load: Callable[..., _ProjectedSelectionDetail]
) -> None:
    monkeypatch.setattr(projected_record, "load_projected_selection_detail", load)


async def test_full_parent_reads_its_members_once_then_paints(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    members = (_monitor("mon"), _monitor("mon-0"))
    owner = _Owner(_session(*members))
    reads: list[tuple[str | None, int]] = []

    def load(artifact_dir: str | None, requests: Any) -> _ProjectedSelectionDetail:
        reads.append((artifact_dir, len(requests)))
        return _found(requests)

    _patch_load(monkeypatch, load)
    # The immediate and the debounced paint share one read.
    owner.paint()
    owner.paint()
    assert owner.paints == []
    await owner.settle()

    assert reads == [(None, 2)]
    assert owner.paints == ["loaded,loaded"]
    assert owner.kicked == 1
    assert owner.selected.record_shape == "full"
    assert all(member.monitor_reason is None for member in members)
    owner.paint()
    assert len(reads) == 1


async def test_busy_index_paints_loading_then_retries_with_backoff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _Owner(_session(_monitor()))
    answers = [True, True, True, False]
    reads = 0

    def load(_dir: str | None, requests: Any) -> _ProjectedSelectionDetail:
        nonlocal reads
        busy = answers[reads]
        reads += 1
        return _ProjectedSelectionDetail(retryable=True) if busy else _found(requests)

    _patch_load(monkeypatch, load)
    owner.paint()
    await owner.settle()
    assert owner.paints == ["loading"]
    # Repaints while the index is busy neither defer nor start another read.
    owner.paint()
    assert owner.paints == ["loading", "loading"]
    assert reads == 1

    while owner.timers and reads < len(answers):
        delay, retry = owner.timers[-1]
        assert delay == projected._BUSY_RETRY_BASE_SECONDS * 2 ** (reads - 1)
        retry()
        await owner.settle()

    assert reads == len(answers)
    assert len(owner.timers) == len(answers) - 1
    assert owner.paints[-1] == "loaded"
    assert owner._projected_record_busy_state is None


async def test_busy_backoff_is_bounded_and_ends_with_the_selection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _Owner(_session(_monitor()))
    reads = 0

    def load(_dir: str | None, _requests: Any) -> _ProjectedSelectionDetail:
        nonlocal reads
        reads += 1
        return _ProjectedSelectionDetail(retryable=True)

    _patch_load(monkeypatch, load)
    owner.paint()
    await owner.settle()
    for _ in range(8):
        owner.timers[-1][1]()
        await owner.settle()
    assert max(delay for delay, _ in owner.timers) == projected._BUSY_RETRY_MAX_SECONDS

    stale_retry = owner.timers[-1][1]
    owner.selected = _session(_row("code", "code", record_shape="full"))
    owner.paint()
    before = (reads, len(owner.paints))
    stale_retry()
    await owner.settle()
    assert (reads, len(owner.paints)) == before


async def test_missing_records_become_unavailable_and_stop_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    owner = _Owner(_session(_monitor("mon"), _monitor("mon-0")))
    reads = 0

    def load(_dir: str | None, requests: Any) -> _ProjectedSelectionDetail:
        nonlocal reads
        reads += 1
        return _ProjectedSelectionDetail(
            turn_details=(
                (requests[0], TurnDetail(available=False)),
                *_found(requests[1:]).turn_details,
            )
        )

    _patch_load(monkeypatch, load)
    owner.paint()
    await owner.settle()
    owner.paint()

    assert owner.paints == ["unavailable,loaded"] * 2
    assert reads == 1


@pytest.mark.parametrize(
    "event", ["selection", "replaced_member", "tab", "cancel", "changed_member"]
)
async def test_late_results_never_land_on_another_generation(
    monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    member = _monitor()
    root = _session(member)
    owner = _Owner(root)
    started, release = Event(), Event()
    late = True

    def load(_dir: str | None, requests: Any) -> _ProjectedSelectionDetail:
        if late:
            started.set()
            assert release.wait(timeout=5)
            return _found(requests, "stale")
        return _found(requests, "current")

    _patch_load(monkeypatch, load)
    owner.paint()
    assert await asyncio.to_thread(started.wait, 5)
    [task] = owner._projected_record_hydration_tasks  # type: ignore[attr-defined]
    if event == "selection":
        owner.selected = _session(_monitor())
    elif event == "replaced_member":
        root.followup_agents = [_monitor()]
        root.runtime_children = root.followup_agents
    elif event == "tab":
        owner.current_tab = "services"
    elif event == "changed_member":
        member.monitor_state = "completed"
    else:
        task.cancel()
    late = False
    release.set()
    await asyncio.gather(task, return_exceptions=True)
    await owner.settle()

    assert not detail_record.projected_agent_hydration_is_pending(root)
    shown = [turn_display_row(root, row) for row in root.followup_agents]
    if event in {"replaced_member", "changed_member"}:
        # The row on screen changed under the read, so it is read again.
        assert [row.monitor_reason for row in shown] == ["current"]
        assert owner.paints[-1] == "loaded"
    else:
        assert [row.monitor_reason for row in shown] == [None]
        assert owner.paints == []


async def test_returning_to_a_row_during_its_read_still_paints_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first, other = _session(_monitor()), _session(_row("code", "code"))
    other.followup_agents[0].record_shape = "full"
    owner = _Owner(first)
    started, release = Event(), Event()

    def load(_dir: str | None, requests: Any) -> _ProjectedSelectionDetail:
        started.set()
        assert release.wait(timeout=5)
        return _found(requests)

    _patch_load(monkeypatch, load)
    owner.paint()
    assert await asyncio.to_thread(started.wait, 5)
    owner.selected = other
    owner.paint()
    owner.selected = first
    owner.paint()
    assert owner.paints == ["loaded"]

    release.set()
    await owner.settle()
    await owner.settle()
    assert owner.paints[-1] == "loaded"
    assert turn_display_row(first, first.followup_agents[0]).monitor_reason
