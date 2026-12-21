"""Witness events for Agents-tab rows a manual This-tab refresh fixes."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.ace.tui.actions.agents import _manual_refresh_witness as witness
from sase.ace.tui.models.agent import Agent, AgentType
from sase.logs import tui_telemetry
from tests.perf.tui_trace.common import _summarize_auto_tick_freshness


def _agent(
    *,
    status: str = "RUNNING",
    cl_name: str = "demo",
    raw_suffix: str = "20260531120000",
    artifacts_dir: str | None = None,
    stop_time: datetime | None = None,
) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=cl_name,
        project_file="/tmp/test.sase",
        status=status,
        start_time=datetime(2026, 5, 31, 12, 0, 0),
        stop_time=stop_time,
        raw_suffix=raw_suffix,
        artifacts_dir=artifacts_dir,
    )


class _WitnessApp:
    def __init__(self) -> None:
        self._agents: list[Agent] = []
        self._unread_completed_agent_ids: set[Any] = set()
        self._manual_unread_agent_ids: set[Any] = set()
        self._fs_watcher: Any = None
        self._active_prompt_bar: Any = None
        self._prompt_last_mounted_at: float | None = None
        self._last_auto_tick_outcome: dict[str, Any] | None = {
            "surfaces_reloaded": 0,
            "surfaces": "",
            "rows_changed": 0,
            "max_staleness_ms": 0,
        }
        self._app_instance_id = "test-instance"
        self._manual_refresh_witness_before: Any = None
        self._manual_refresh_witness_context: Any = None
        self._manual_refresh_witness_tasks: set[asyncio.Task[None]] = set()


def _watcher(*, alive: bool = True, watched: dict[str, int] | None = None) -> Any:
    return SimpleNamespace(
        _thread=SimpleNamespace(is_alive=lambda: alive),
        _stop_event=SimpleNamespace(is_set=lambda: False),
        _wd_by_path=watched or {},
    )


async def _drain_witness(app: _WitnessApp) -> None:
    for _ in range(200):
        tasks = tuple(app._manual_refresh_witness_tasks)
        if not tasks:
            return
        await asyncio.gather(*tasks)
    raise AssertionError("manual refresh witness tasks did not drain")


def test_diff_reports_added_removed_and_status_change() -> None:
    running = _agent()
    done = _agent(status="DONE", stop_time=datetime(2026, 5, 31, 13, 0, 0))
    extra = _agent(cl_name="other", raw_suffix="20260531120100")
    app = _WitnessApp()
    app._agents = [running]
    before = witness.capture_visible_row_projection(app)
    app._agents = [done, extra]
    after = witness.capture_visible_row_projection(app)

    diffs = {
        item.identity: item
        for item in witness._diff_visible_row_projections(before, after)
    }
    assert diffs[running.identity].change_kind == "changed"
    assert diffs[running.identity].before is not None
    assert diffs[running.identity].after is not None
    assert diffs[running.identity].before.status == "RUNNING"
    assert diffs[running.identity].after.status == "DONE"
    assert diffs[extra.identity].change_kind == "added"


def test_unchanged_projection_has_no_diffs() -> None:
    app = _WitnessApp()
    app._agents = [_agent()]
    before = witness.capture_visible_row_projection(app)
    after = witness.capture_visible_row_projection(app)
    assert witness._diff_visible_row_projections(before, after) == ()


def test_records_carry_every_attribution_field(tmp_path: Path) -> None:
    artifacts = tmp_path / "agent"
    artifacts.mkdir()
    (artifacts / "done.json").write_text("{}", encoding="utf-8")
    before_row = witness._VisibleRowProjection(
        identity=(AgentType.RUNNING, "demo", "20260531120000"),
        status="RUNNING",
        unread=False,
        artifacts_dir=str(artifacts),
        poll_eligible=True,
    )
    after_row = witness._VisibleRowProjection(
        identity=before_row.identity,
        status="DONE",
        unread=True,
        artifacts_dir=str(artifacts),
        poll_eligible=False,
    )
    diff = witness._VisibleRowDiff(
        identity=before_row.identity,
        change_kind="changed",
        before=before_row,
        after=after_row,
    )
    context = {
        "watcher_thread_alive": True,
        "prompt_mounted": True,
        "prompt_last_mounted_at": 1.0,
        "last_auto_tick": {"rows_changed": 0, "max_staleness_ms": 0},
        "app_instance_id": "test-instance",
        "watched_paths": (str(artifacts),),
    }

    records = witness._build_manual_fixed_records((diff,), context)
    assert len(records) == 1
    record = records[0]
    missing = witness.MANUAL_FIXED_ATTRIBUTION_FIELDS - record.keys()
    assert not missing, missing
    assert record["event"] == witness.MANUAL_FIXED_EVENT
    assert record["identity"] == {
        "type": "run",
        "cl_name": "demo",
        "raw_suffix": "20260531120000",
    }
    assert record["change_kind"] == "changed"
    assert record["old_status"] == "RUNNING"
    assert record["new_status"] == "DONE"
    assert record["changed_fields"] == ["status", "unread"]
    assert isinstance(record["staleness_ms"], int)
    assert record["dir_watched"] is True
    assert record["poll_eligible"] is False
    assert record["prompt_mounted_since_change"] is True
    assert record["watcher_thread_alive"] is True
    assert record["last_auto_tick"] == {"rows_changed": 0, "max_staleness_ms": 0}


@pytest.mark.asyncio
async def test_changing_manual_load_emits_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "tui_agent_loads.jsonl"
    monkeypatch.setattr(tui_telemetry, "TUI_AGENT_LOADS_JSONL", str(path))
    artifacts = tmp_path / "agent"
    artifacts.mkdir()
    (artifacts / "agent_meta.json").write_text("{}", encoding="utf-8")
    app = _WitnessApp()
    app._fs_watcher = _watcher(watched={str(artifacts): 1})
    app._agents = [_agent(artifacts_dir=str(artifacts))]
    app._last_auto_tick_outcome = {
        "surfaces_reloaded": 1,
        "surfaces": "axe",
        "rows_changed": 0,
        "max_staleness_ms": 0,
    }
    witness.note_manual_this_tab_refresh(app)
    app._agents = [
        _agent(
            status="DONE",
            artifacts_dir=str(artifacts),
            stop_time=datetime(2026, 5, 31, 13, 0, 0),
        )
    ]
    witness.maybe_emit_manual_refresh_witness(app)
    await _drain_witness(app)

    records = [
        json.loads(line) for line in path.read_text().splitlines() if line.strip()
    ]
    assert len(records) == 1
    record = records[0]
    assert witness.MANUAL_FIXED_ATTRIBUTION_FIELDS <= record.keys()
    assert record["event"] == "refresh.manual_fixed"
    assert record["change_kind"] == "changed"
    assert record["old_status"] == "RUNNING"
    assert record["new_status"] == "DONE"
    assert record["dir_watched"] is True
    assert record["watcher_thread_alive"] is True
    assert record["last_auto_tick"]["surfaces"] == "axe"


@pytest.mark.asyncio
async def test_unchanged_manual_load_emits_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "tui_agent_loads.jsonl"
    monkeypatch.setattr(tui_telemetry, "TUI_AGENT_LOADS_JSONL", str(path))
    app = _WitnessApp()
    app._agents = [_agent()]
    witness.note_manual_this_tab_refresh(app)
    witness.maybe_emit_manual_refresh_witness(app)
    await _drain_witness(app)
    assert not path.exists()
    assert app._manual_refresh_witness_before is None


def test_event_write_never_runs_on_the_pump(monkeypatch: pytest.MonkeyPatch) -> None:
    scheduled: list[dict[str, str]] = []
    writes: list[dict[str, Any]] = []

    def _fake_spawn(owner: Any, coro: Any, *, name: str, registry_attr: str) -> None:
        scheduled.append({"name": name, "registry_attr": registry_attr})
        coro.close()
        return None

    monkeypatch.setattr(witness, "spawn_pump_free_task", _fake_spawn)
    monkeypatch.setattr(tui_telemetry, "log_tui_agent_load", writes.append)
    app = _WitnessApp()
    app._agents = [_agent()]
    witness.note_manual_this_tab_refresh(app)
    app._agents = [_agent(status="WAITING")]
    witness.maybe_emit_manual_refresh_witness(app)
    assert scheduled == [
        {
            "name": "sase-manual-refresh-witness",
            "registry_attr": "_manual_refresh_witness_tasks",
        }
    ]
    assert writes == []


@pytest.mark.asyncio
async def test_attach_auto_tick_freshness_records_row_drift() -> None:
    app = _WitnessApp()
    app._agents = [_agent()]
    before = witness.capture_visible_row_projection(app)
    app._agents = [_agent(status="DONE", stop_time=datetime(2026, 5, 31, 13, 0, 0))]
    extra: dict[str, Any] = {"surfaces_reloaded": 1, "surfaces": "agents"}
    await witness.attach_auto_tick_freshness(app, extra, before)
    assert extra["rows_changed"] == 1
    assert extra["max_staleness_ms"] == 0
    assert app._last_auto_tick_outcome == {
        "surfaces_reloaded": 1,
        "surfaces": "agents",
        "rows_changed": 1,
        "max_staleness_ms": 0,
    }


def test_auto_tick_freshness_summarizer_reports_r1_fields() -> None:
    summary = _summarize_auto_tick_freshness(
        [
            {
                "span": "refresh.auto_tick",
                "rows_changed": 2,
                "max_staleness_ms": 40,
            },
            {
                "span": "refresh.auto_tick",
                "rows_changed": 0,
                "max_staleness_ms": 0,
            },
            {"span": "other", "rows_changed": 9},
        ]
    )
    assert summary["n"] == 2.0
    assert summary["rows_changed"] is not None
    assert summary["rows_changed"]["max_ms"] == 2.0
    assert summary["max_staleness_ms"] is not None
    assert summary["max_staleness_ms"]["max_ms"] == 40.0
