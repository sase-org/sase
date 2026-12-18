"""Tests for monitor discovery and listing in :mod:`sase.monitor.store`."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from sase.monitor.models import MonitorLaneError
from sase.monitor.store import get_monitor, list_monitors, read_monitor_marker
from sase.monitor.store_lane import (
    _pinned_caller_record,
    active_monitor_for_lane,
    caller_artifacts_dir,
    default_caller,
    durable_lane_for_record,
    has_any_monitor,
    monitor_blocking_start_for_lane,
    resolve_caller_agent,
    resolve_exact_agent,
    resolve_lane,
)

from ._fixtures import make_starter_agent, patch_project_records, record_from_disk


@pytest.fixture(autouse=True)
def _sandbox_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))


def test_default_caller_returns_exact_sase_agent_name() -> None:
    assert default_caller({"SASE_AGENT_NAME": "sase-m6.6.1.5"}) == "sase-m6.6.1.5"
    assert default_caller({"SASE_AGENT_NAME": "02i--code"}) == "02i--code"
    assert default_caller({}) is None


def test_caller_artifacts_dir_returns_the_env_value_when_present() -> None:
    assert caller_artifacts_dir({"SASE_ARTIFACTS_DIR": "/work/artifacts"}) == (
        "/work/artifacts"
    )
    assert caller_artifacts_dir({}) is None


def test_resolve_lane_picks_the_newest_agent_session_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    older = make_starter_agent(
        "proj", "20260812120000", "acme--0", agent_session="acme"
    )
    newer = make_starter_agent(
        "proj", "20260812130000", "acme--mon", agent_session="acme"
    )
    patch_project_records(monkeypatch, [older, newer])

    ctx = resolve_lane("proj", "acme")

    assert ctx.record.artifact_dir == newer


def test_resolve_exact_agent_ignores_newer_sibling_and_agent_session_artifacts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caller = make_starter_agent(
        "proj",
        "20260812120000",
        "sase-m6.6.1.5",
        workspace_num=12,
        workspace_dir="/work/12",
    )
    sibling = make_starter_agent(
        "proj",
        "20260812125000",
        "sase-m6.6.1",
        workspace_num=7,
        workspace_dir="/work/7",
    )
    land = make_starter_agent(
        "proj",
        "20260812130000",
        "sase-m6.10",
        workspace_num=0,
        workspace_dir="/work/primary",
    )
    agent_session_member = make_starter_agent(
        "proj",
        "20260812120500",
        "02i--code",
        agent_session="02i",
        workspace_num=12,
        workspace_dir="/work/12",
    )
    settled_monitor = make_starter_agent(
        "proj",
        "20260812140000",
        "02i--mon-6",
        agent_session="02i",
        agent_session_role="monitor",
        monitor_id="oldmon",
        monitor_state="completed",
        monitor_settled=True,
        workspace_num=0,
        workspace_dir="/work/primary",
    )
    patch_project_records(
        monkeypatch, [caller, sibling, land, agent_session_member, settled_monitor]
    )

    phase = resolve_exact_agent("proj", "sase-m6.6.1.5")
    member = resolve_exact_agent("proj", "02i--code")
    collapsed_phase = resolve_lane("proj", "sase-m6.6.1")
    agent_session_lane = resolve_lane("proj", "02i")

    assert phase.record.artifact_dir == caller
    assert member.record.artifact_dir == agent_session_member
    assert collapsed_phase.record.artifact_dir == sibling
    assert agent_session_lane.record.artifact_dir == settled_monitor


def test_resolve_caller_agent_pins_the_callers_artifacts_dir_over_a_newer_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    older = make_starter_agent(
        "proj", "20260812120000", "046--plan", agent_session="046"
    )
    newer = make_starter_agent(
        "proj", "20260812130000", "046--code", agent_session="046"
    )
    patch_project_records(monkeypatch, [older, newer])

    ctx = resolve_caller_agent("proj", "046", artifacts_dir=older)

    assert ctx.record.artifact_dir == older


def test_resolve_caller_agent_agent_session_container_resolves_to_newest_non_monitor_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    plan = make_starter_agent(
        "proj", "20260812110000", "046--plan", agent_session="046"
    )
    code = make_starter_agent(
        "proj", "20260812120000", "046--code", agent_session="046"
    )
    settled_monitor = make_starter_agent(
        "proj",
        "20260812140000",
        "046--mon-6",
        agent_session="046",
        agent_session_role="monitor",
        monitor_id="oldmon",
        monitor_state="completed",
        monitor_settled=True,
    )
    other_agent_session = make_starter_agent(
        "proj", "20260812150000", "other--code", agent_session="other"
    )
    patch_project_records(
        monkeypatch, [plan, code, settled_monitor, other_agent_session]
    )

    ctx = resolve_caller_agent("proj", "046")

    assert ctx.record.artifact_dir == code


def test_resolve_caller_agent_exact_name_wins_over_agent_session_and_sibling_records(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    phase_caller = make_starter_agent("proj", "20260812120000", "sase-m6.6.1.5")
    sibling = make_starter_agent("proj", "20260812125000", "sase-m6.6.1")
    land = make_starter_agent("proj", "20260812130000", "sase-m6.10")
    agent_session_member = make_starter_agent(
        "proj", "20260812120500", "02i--code", agent_session="02i"
    )
    patch_project_records(
        monkeypatch, [phase_caller, sibling, land, agent_session_member]
    )

    phase_ctx = resolve_caller_agent("proj", "sase-m6.6.1.5")
    member_ctx = resolve_caller_agent("proj", "02i--code")

    assert phase_ctx.record.artifact_dir == phase_caller
    assert member_ctx.record.artifact_dir == agent_session_member


def test_resolve_caller_agent_ignores_a_foreign_artifacts_dir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    caller_record = make_starter_agent(
        "proj", "20260812120000", "acme--code", agent_session="acme"
    )
    foreign = make_starter_agent(
        "proj", "20260812130000", "other--code", agent_session="other"
    )
    patch_project_records(monkeypatch, [caller_record, foreign])

    ctx = resolve_caller_agent("proj", "acme", artifacts_dir=foreign)

    assert ctx.record.artifact_dir == caller_record


def test_resolve_caller_agent_raises_a_usage_error_when_unresolvable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_project_records(monkeypatch, [])

    with pytest.raises(MonitorLaneError, match=r"-a/--agent"):
        resolve_caller_agent("proj", "ghost")


def test_durable_lane_for_record_prefers_agent_session_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bare = make_starter_agent("proj", "20260812120000", "sase-m6.6.1.5")
    member = make_starter_agent(
        "proj", "20260812121000", "02i--code", agent_session="02i"
    )
    patch_project_records(monkeypatch, [bare, member])

    bare_record = resolve_exact_agent("proj", "sase-m6.6.1.5").record
    member_record = resolve_exact_agent("proj", "02i--code").record

    assert durable_lane_for_record(bare_record, fallback="sase-m6.6.1.5") == (
        "sase-m6.6.1.5"
    )
    assert durable_lane_for_record(member_record, fallback="02i--code") == "02i"


def test_resolve_lane_raises_when_lane_is_unknown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_project_records(monkeypatch, [])

    with pytest.raises(MonitorLaneError):
        resolve_lane("proj", "ghost")


def test_active_monitor_for_lane_ignores_other_lanes_and_terminal_monitors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running_other_lane = make_starter_agent(
        "proj",
        "20260812120000",
        "other--mon",
        agent_session="other",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="running",
    )
    terminal_same_lane = make_starter_agent(
        "proj",
        "20260812121000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="bbb",
        monitor_state="completed",
        monitor_settled=True,
    )
    running_same_lane = make_starter_agent(
        "proj",
        "20260812122000",
        "acme--mon-0",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="ccc",
        monitor_state="running",
        monitor_command="sleep 60",
        pid=os.getpid(),
    )
    patch_project_records(
        monkeypatch, [running_other_lane, terminal_same_lane, running_same_lane]
    )

    found = active_monitor_for_lane("proj", "acme")

    assert found is not None
    assert found.artifact_dir == running_same_lane


def test_active_monitor_for_lane_keeps_unsettled_terminal_meta_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    unsettled_same_lane = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="completed",
        monitor_settled=False,
        # A live supervisor is still settling it.
        pid=os.getpid(),
    )
    patch_project_records(monkeypatch, [unsettled_same_lane])

    found = active_monitor_for_lane("proj", "acme")

    assert found is not None
    assert found.artifact_dir == unsettled_same_lane


def test_has_any_monitor_is_true_once_any_monitor_member_exists(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_project_records(monkeypatch, [])
    assert has_any_monitor("proj", "acme") is False

    monitor_dir = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="completed",
    )
    patch_project_records(monkeypatch, [monitor_dir])
    assert has_any_monitor("proj", "acme") is True


def test_get_monitor_returns_none_for_an_unknown_artifacts_dir(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_project_records(monkeypatch, [])
    assert get_monitor("proj", "/nowhere") is None


def test_read_monitor_marker_returns_none_for_a_missing_artifacts_dir(
    tmp_path: Path,
) -> None:
    assert read_monitor_marker("proj", str(tmp_path / "nowhere")) is None


def test_read_monitor_marker_does_not_query_the_artifact_index(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monitor_dir = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="running",
        monitor_command="sleep 60",
        monitor_stop_status="MONITORED",
    )

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("read_monitor_marker must not query the artifact index")

    monkeypatch.setattr("sase.monitor.store.project_records", _fail)

    record = read_monitor_marker("proj", monitor_dir)

    assert record is not None
    assert record.monitor_id == "aaa"
    assert record.monitor_state == "running"
    assert record.command == "sleep 60"


def test_read_monitor_marker_reflects_a_settled_done_marker() -> None:
    monitor_dir = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="completed",
        monitor_settled=True,
        monitor_command="true",
    )
    done_path = Path(monitor_dir) / "done.json"
    done_path.write_text(
        json.dumps({"outcome": "monitored", "monitor_state": "completed"}),
        encoding="utf-8",
    )

    record = read_monitor_marker("proj", monitor_dir)

    assert record is not None
    assert record.monitor_state == "completed"
    assert record.is_terminal is True


def test_list_monitors_defaults_to_every_project_newest_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    older = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="running",
    )
    newer = make_starter_agent(
        "other",
        "20260812130000",
        "beta--mon",
        agent_session="beta",
        agent_session_role="monitor",
        monitor_id="bbb",
        monitor_state="completed",
    )
    patch_project_records(monkeypatch, [older, newer])

    records = list_monitors()

    assert [record.monitor_id for record in records] == ["bbb", "aaa"]


def test_list_monitors_scopes_to_one_project(monkeypatch: pytest.MonkeyPatch) -> None:
    in_scope = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="running",
    )
    out_of_scope = make_starter_agent(
        "other",
        "20260812130000",
        "beta--mon",
        agent_session="beta",
        agent_session_role="monitor",
        monitor_id="bbb",
        monitor_state="running",
    )
    patch_project_records(monkeypatch, [in_scope, out_of_scope])

    records = list_monitors(project="proj")

    assert [record.monitor_id for record in records] == ["aaa"]


def _legacy_false_positive_monitor(
    project: str = "proj",
    timestamp: str = "20260812110000",
    *,
    agent_session: str = "acme",
) -> str:
    return make_starter_agent(
        project,
        timestamp,
        "02i--7",
        agent_session=agent_session,
        agent_session_role="monitor",
    )


def test_list_monitors_skips_legacy_false_positive_monitor_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    false_positive = _legacy_false_positive_monitor()
    running = make_starter_agent(
        "proj",
        "20260812120000",
        "acme--mon",
        agent_session="acme",
        agent_session_role="monitor",
        monitor_id="aaa",
        monitor_state="running",
        pid=os.getpid(),
    )
    terminal = make_starter_agent(
        "other",
        "20260812130000",
        "beta--mon",
        agent_session="beta",
        agent_session_role="monitor",
        monitor_id="bbb",
        monitor_state="completed",
        monitor_settled=True,
    )
    patch_project_records(monkeypatch, [false_positive, running, terminal])

    all_records = list_monitors()
    scoped = list_monitors(project="proj")

    assert [record.monitor_id for record in all_records] == ["bbb", "aaa"]
    assert [record.monitor_id for record in scoped] == ["aaa"]
    assert has_any_monitor("proj", "acme") is True
    assert has_any_monitor("proj", "ghost") is False
    found = active_monitor_for_lane("proj", "acme")
    assert found is not None
    assert found.artifact_dir == running
    assert get_monitor("proj", false_positive) is None
    blocking = monitor_blocking_start_for_lane("proj", "acme")
    assert blocking is not None
    assert blocking.monitor_id == "aaa"


def test_has_any_monitor_ignores_false_positive_role_only_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    false_positive = _legacy_false_positive_monitor(agent_session="acme")
    patch_project_records(monkeypatch, [false_positive])

    assert has_any_monitor("proj", "acme") is False
    assert list_monitors() == []
    assert active_monitor_for_lane("proj", "acme") is None
    assert monitor_blocking_start_for_lane("proj", "acme") is None


_SIBLING_SESSION = "sase-1yx.8.1.8.1.land"


def test_resolve_caller_agent_pins_suffixed_sibling_to_inprocess_successor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    predecessor = make_starter_agent(
        "proj",
        "20260812120000",
        f"{_SIBLING_SESSION}--1",
        agent_session=_SIBLING_SESSION,
    )
    successor = make_starter_agent(
        "proj",
        "20260812130000",
        f"{_SIBLING_SESSION}--code",
        agent_session=_SIBLING_SESSION,
    )
    patch_project_records(monkeypatch, [predecessor, successor])

    ctx = resolve_caller_agent(
        "proj", f"{_SIBLING_SESSION}--1", artifacts_dir=successor
    )

    assert ctx.record.artifact_dir == successor
    assert ctx.record.agent_meta is not None
    assert ctx.record.agent_meta.name == f"{_SIBLING_SESSION}--code"


@pytest.mark.parametrize(
    ("caller", "name", "meta"),
    [
        ("other--1", "acme--code", {"agent_session": "acme"}),
        ("acme--1", "acme--code", {"agent_session": "other"}),
        ("acme--1", "acme", {}),
        (
            "acme--1",
            "acme--mon",
            {
                "agent_session": "acme",
                "agent_session_role": "monitor",
                "monitor_id": "mon1",
                "monitor_state": "running",
            },
        ),
        (
            "acme--1",
            "acme--gate",
            {
                "agent_session": "acme",
                "agent_session_role": "gate",
                "turn_kind": "gate",
            },
        ),
        ("research.6h", "research.6h.plan", {"agent_clan": "research.6h"}),
    ],
    ids=[
        "foreign-session-sibling",
        "mismatched-agent-session",
        "bare-solo",
        "monitor-member",
        "gate-turn",
        "clan-member",
    ],
)
def test_pinned_caller_record_rejects_foreign_and_non_agent_pins(
    caller: str,
    name: str,
    meta: dict[str, object],
) -> None:
    artifacts_dir = make_starter_agent("proj", "20260812140000", name, **meta)
    record = record_from_disk(artifacts_dir)

    assert _pinned_caller_record([record], caller, artifacts_dir) is None
