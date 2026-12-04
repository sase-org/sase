"""Busy budgets for monitor-start ToolRun join operations.

Every synchronous ToolRun lifecycle call on the monitor start, adopt, and
cleanup paths passes ``MONITOR_TOOL_RUN_BUSY_TIMEOUT_MS`` so a brief store
contention spike does not abort the monitor. Busy join/reserve failures
carry safe-retry guidance while still reporting ``no monitor started``.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

BUSY_MESSAGE = "tool run store is busy: timed out waiting for the store"


def test_busy_timeout_matches_admission_precedent() -> None:
    from sase.monitor.models import MONITOR_TOOL_RUN_BUSY_TIMEOUT_MS
    from sase.tool.admission import _BUSY_TIMEOUT_MS

    assert MONITOR_TOOL_RUN_BUSY_TIMEOUT_MS == 2_000
    assert MONITOR_TOOL_RUN_BUSY_TIMEOUT_MS == _BUSY_TIMEOUT_MS


def test_reserve_staged_join_passes_busy_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.monitor import start_prepare

    calls: dict[str, Any] = {}

    def fake_reserve(
        request: object, *, busy_timeout_ms: int = 0, **_kwargs: Any
    ) -> dict[str, Any]:
        calls["request"] = request
        calls["busy_timeout_ms"] = busy_timeout_ms
        return {"outcome": "reserved"}

    monkeypatch.setattr("sase.core.tool_run.tool_run_reserve_staged_join", fake_reserve)
    start_prepare._reserve_staged_join(
        "run-1",
        staged_id="staged-1",
        monitor_id="mon-1",
        agent="agent-1",
        artifacts_dir="/nonexistent",
        bound_completion_ref=None,
    )
    assert calls["busy_timeout_ms"] == 2_000


def test_record_monitor_join_passes_busy_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.monitor import start_launch

    calls: dict[str, Any] = {}

    def fake_join(
        request: object, *, busy_timeout_ms: int = 0, **_kwargs: Any
    ) -> dict[str, Any]:
        calls["request"] = request
        calls["busy_timeout_ms"] = busy_timeout_ms
        return {"outcome": "joined"}

    monkeypatch.setattr("sase.core.tool_run.tool_run_join", fake_join)
    start_launch._record_monitor_join(
        "run-1",
        "mon-1",
        artifacts_dir="/nonexistent",
        bound_completion_ref=None,
    )
    assert calls["busy_timeout_ms"] == 2_000


def test_release_monitor_join_passes_busy_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.monitor import start_launch

    calls: dict[str, Any] = {}

    def fake_release(
        request: object, *, busy_timeout_ms: int = 0, **_kwargs: Any
    ) -> dict[str, Any]:
        calls["busy_timeout_ms"] = busy_timeout_ms
        return {"outcome": "released"}

    monkeypatch.setattr("sase.core.tool_run.tool_run_release_join", fake_release)
    start_launch._release_monitor_join("run-1", "mon-1")
    assert calls["busy_timeout_ms"] == 2_000


def test_activate_staged_join_passes_busy_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.monitor import start_launch

    calls: dict[str, Any] = {}

    def fake_activate(
        request: object, *, busy_timeout_ms: int = 0, **_kwargs: Any
    ) -> dict[str, Any]:
        calls["busy_timeout_ms"] = busy_timeout_ms
        return {"outcome": "activated"}

    monkeypatch.setattr(
        "sase.core.tool_run.tool_run_activate_staged_join", fake_activate
    )
    start_launch._activate_staged_join(
        "run-1",
        staged_id="staged-1",
        monitor_id="mon-1",
        artifacts_dir="/nonexistent",
        bound_completion_ref=None,
    )
    assert calls["busy_timeout_ms"] == 2_000


def test_adopt_release_staged_join_passes_busy_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.monitor import _start_stage_adopt_flow

    calls: dict[str, Any] = {}

    def fake_release(
        request: object, *, busy_timeout_ms: int = 0, **_kwargs: Any
    ) -> dict[str, Any]:
        calls["busy_timeout_ms"] = busy_timeout_ms
        return {"outcome": "released"}

    monkeypatch.setattr("sase.core.tool_run.tool_run_release_staged_join", fake_release)
    context = SimpleNamespace(staged_id="staged-1", monitor_id="mon-1")
    _start_stage_adopt_flow._release_staged_join_reservation(context, "run-1")
    assert calls["busy_timeout_ms"] == 2_000


def test_cleanup_release_staged_join_passes_busy_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.monitor import start_stage_cleanup

    calls: dict[str, Any] = {}

    def fake_release(
        request: object, *, busy_timeout_ms: int = 0, **_kwargs: Any
    ) -> dict[str, Any]:
        calls["busy_timeout_ms"] = busy_timeout_ms
        return {"outcome": "released"}

    monkeypatch.setattr("sase.core.tool_run.tool_run_release_staged_join", fake_release)
    assert (
        start_stage_cleanup._release_staged_join("run-1", "staged-1", "mon-1") is True
    )
    assert calls["busy_timeout_ms"] == 2_000


def test_busy_reserve_failure_carries_retry_guidance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.monitor import start_prepare
    from sase.monitor.models import MonitorError

    def fake_reserve(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError(BUSY_MESSAGE)

    teardown_calls: list[str] = []
    monkeypatch.setattr("sase.core.tool_run.tool_run_reserve_staged_join", fake_reserve)
    monkeypatch.setattr(
        "sase.monitor.start_prepare._teardown_prepare_failure",
        lambda _dir, _ref, _mid, message: teardown_calls.append(message),
    )
    with pytest.raises(MonitorError) as excinfo:
        start_prepare._reserve_staged_join(
            "run-1",
            staged_id="staged-1",
            monitor_id="mon-1",
            agent="agent-1",
            artifacts_dir="/nonexistent",
            bound_completion_ref=None,
        )
    message = str(excinfo.value)
    assert "no monitor started" in message
    assert "sase tool show run-1" in message
    assert "transiently contended" in message
    assert "rerunning the same `sase monitor start` command is safe" in message
    # The member is still torn down exactly as before.
    assert len(teardown_calls) == 1


def test_busy_join_failure_carries_retry_guidance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.monitor import start_launch
    from sase.monitor.models import MonitorError

    def fake_join(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError(BUSY_MESSAGE)

    teardown_calls: list[str] = []
    monkeypatch.setattr("sase.core.tool_run.tool_run_join", fake_join)
    monkeypatch.setattr(
        "sase.monitor.start_launch._teardown_refused_join",
        lambda _dir, _ref, _mid, message, **_kw: teardown_calls.append(message),
    )
    with pytest.raises(MonitorError) as excinfo:
        start_launch._record_monitor_join(
            "run-1",
            "mon-1",
            artifacts_dir="/nonexistent",
            bound_completion_ref=None,
        )
    message = str(excinfo.value)
    assert "no monitor started" in message
    assert "sase tool show run-1" in message
    assert "transiently contended" in message
    assert "rerunning the same `sase monitor start` command is safe" in message
    assert len(teardown_calls) == 1


def test_busy_activate_failure_carries_retry_guidance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.monitor import start_launch
    from sase.monitor.models import MonitorError

    def fake_activate(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError(BUSY_MESSAGE)

    teardown_calls: list[str] = []
    monkeypatch.setattr(
        "sase.core.tool_run.tool_run_activate_staged_join", fake_activate
    )
    monkeypatch.setattr(
        "sase.monitor.start_launch._teardown_refused_join",
        lambda _dir, _ref, _mid, message, **_kw: teardown_calls.append(message),
    )
    with pytest.raises(MonitorError) as excinfo:
        start_launch._activate_staged_join(
            "run-1",
            staged_id="staged-1",
            monitor_id="mon-1",
            artifacts_dir="/nonexistent",
            bound_completion_ref=None,
        )
    message = str(excinfo.value)
    assert "no monitor started" in message
    assert "sase tool show run-1" in message
    assert "transiently contended" in message
    assert "rerunning the same `sase monitor start` command is safe" in message
    assert len(teardown_calls) == 1


def test_non_busy_failures_carry_no_retry_guidance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.monitor import start_launch, start_prepare
    from sase.monitor.models import MonitorError

    def fake_fail(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        raise RuntimeError("boom")

    monkeypatch.setattr("sase.core.tool_run.tool_run_join", fake_fail)
    monkeypatch.setattr(
        "sase.monitor.start_launch._teardown_refused_join",
        lambda *args, **kwargs: None,
    )
    with pytest.raises(MonitorError) as join_excinfo:
        start_launch._record_monitor_join(
            "run-1",
            "mon-1",
            artifacts_dir="/nonexistent",
            bound_completion_ref=None,
        )
    assert "transiently contended" not in str(join_excinfo.value)
    assert "no monitor started" in str(join_excinfo.value)

    monkeypatch.setattr("sase.core.tool_run.tool_run_reserve_staged_join", fake_fail)
    monkeypatch.setattr(
        "sase.monitor.start_prepare._teardown_prepare_failure",
        lambda *args, **kwargs: None,
    )
    with pytest.raises(MonitorError) as reserve_excinfo:
        start_prepare._reserve_staged_join(
            "run-1",
            staged_id="staged-1",
            monitor_id="mon-1",
            agent="agent-1",
            artifacts_dir="/nonexistent",
            bound_completion_ref=None,
        )
    assert "transiently contended" not in str(reserve_excinfo.value)
    assert "no monitor started" in str(reserve_excinfo.value)
