"""Sibling and external holds: arming after producers settle."""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.agent.launch_types import AgentLaunchResult
from sase.core.agent_hold_facade import list_agent_holds_without_liveness
from sase.core.agent_launch_wire import (
    HoldFieldsWire,
    LaunchConditionWire,
    LaunchUnitWire,
    WaitTargetWire,
)
from sase.feature_flags import override_flags
from tests._launch_admission_helpers import (
    add_agent_record as _add_agent_record,
    agent_unit as _agent_unit,
    code as _code,
    finish_agent_record as _finish_agent_record,
    plan as _plan,
    run_plan as _run_plan,
)


def _sibling_waits_on(logical_id: str) -> list[WaitTargetWire]:
    return [WaitTargetWire(kind="logical", logical_id=logical_id, source="%wait")]


def test_sibling_hold_armed_only_after_agent_producer_settles(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    artifacts_dir = _add_agent_record("builder", pid=os.getpid())
    launch_plan = _plan(
        _agent_unit("unit-1"),
        _agent_unit(
            "unit-2",
            source_order=1,
            waits=_sibling_waits_on("unit-1"),
            hold=HoldFieldsWire(future=True),
        ),
    )

    def dispatcher(
        unit: LaunchUnitWire, fingerprint: str
    ) -> tuple[bool, str | None, str | None, list[AgentLaunchResult]]:
        del fingerprint
        if unit.logical_id == "unit-1":
            return (
                True,
                "builder",
                None,
                [
                    AgentLaunchResult(
                        pid=os.getpid(),
                        workspace_num=1,
                        workspace_dir=str(tmp_path / "ws"),
                        output_path=str(tmp_path / "out.log"),
                        artifacts_dir=str(artifacts_dir),
                        agent_name="builder",
                    )
                ],
            )
        return True, "second", None, []

    with override_flags():
        blocked, _ = _run_plan(
            tmp_path,
            launch_plan,
            request_id="req-sibling-agent",
            agent_dispatcher=dispatcher,
        )
        assert blocked.admission_complete is False
        assert list_agent_holds_without_liveness() == []

        _finish_agent_record(artifacts_dir, "completed")
        settled, _ = _run_plan(
            tmp_path,
            launch_plan,
            request_id="req-sibling-agent",
            agent_dispatcher=dispatcher,
        )

    assert settled.admission_complete is True
    holds = list_agent_holds_without_liveness()
    assert [hold["armer"]["key"] for hold in holds] == [
        "launch:req-sibling-agent/unit-2"
    ]


def test_sibling_chain_does_not_block_root_producer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    root_dir = _add_agent_record("root-builder", pid=os.getpid())
    launch_plan = _plan(
        _agent_unit("unit-1"),
        _agent_unit("unit-2", source_order=1, waits=_sibling_waits_on("unit-1")),
        _agent_unit(
            "unit-3",
            source_order=2,
            waits=_sibling_waits_on("unit-2"),
            hold=HoldFieldsWire(future=True),
        ),
    )
    middle_dir: dict[str, Path] = {}

    def dispatcher(
        unit: LaunchUnitWire, fingerprint: str
    ) -> tuple[bool, str | None, str | None, list[AgentLaunchResult]]:
        del fingerprint
        if unit.logical_id == "unit-1":
            return (
                True,
                "root-builder",
                None,
                [
                    AgentLaunchResult(
                        pid=os.getpid(),
                        workspace_num=1,
                        workspace_dir=str(tmp_path / "ws"),
                        output_path=str(tmp_path / "out.log"),
                        artifacts_dir=str(root_dir),
                        agent_name="root-builder",
                    )
                ],
            )
        if unit.logical_id == "unit-2":
            assert "middle" not in middle_dir
            middle_dir["middle"] = _add_agent_record(
                "middle-builder", pid=os.getpid(), timestamp="20261212110000"
            )
            return (
                True,
                "middle-builder",
                None,
                [
                    AgentLaunchResult(
                        pid=os.getpid(),
                        workspace_num=1,
                        workspace_dir=str(tmp_path / "ws"),
                        output_path=str(tmp_path / "out.log"),
                        artifacts_dir=str(middle_dir["middle"]),
                        agent_name="middle-builder",
                    )
                ],
            )
        return True, "leaf", None, []

    with override_flags():
        first, _ = _run_plan(
            tmp_path,
            launch_plan,
            request_id="req-sibling-chain",
            agent_dispatcher=dispatcher,
        )
        assert first.admission_complete is False
        assert list_agent_holds_without_liveness() == []

        _finish_agent_record(root_dir, "completed")
        second, _ = _run_plan(
            tmp_path,
            launch_plan,
            request_id="req-sibling-chain",
            agent_dispatcher=dispatcher,
        )
        assert second.admission_complete is False
        assert list_agent_holds_without_liveness() == []

        assert "middle" in middle_dir
        _finish_agent_record(middle_dir["middle"], "completed")
        third, _ = _run_plan(
            tmp_path,
            launch_plan,
            request_id="req-sibling-chain",
            agent_dispatcher=dispatcher,
        )

    assert third.admission_complete is True
    holds = list_agent_holds_without_liveness()
    assert [hold["armer"]["key"] for hold in holds] == [
        "launch:req-sibling-chain/unit-3"
    ]


def test_coordinator_restart_arms_sibling_hold_exactly_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    artifacts_dir = _add_agent_record("builder", pid=os.getpid())
    launch_plan = _plan(
        _agent_unit("unit-1"),
        _agent_unit(
            "unit-2",
            source_order=1,
            waits=_sibling_waits_on("unit-1"),
            hold=HoldFieldsWire(future=True),
        ),
    )

    def dispatcher(
        unit: LaunchUnitWire, fingerprint: str
    ) -> tuple[bool, str | None, str | None, list[AgentLaunchResult]]:
        del fingerprint
        if unit.logical_id == "unit-1":
            return (
                True,
                "builder",
                None,
                [
                    AgentLaunchResult(
                        pid=os.getpid(),
                        workspace_num=1,
                        workspace_dir=str(tmp_path / "ws"),
                        output_path=str(tmp_path / "out.log"),
                        artifacts_dir=str(artifacts_dir),
                        agent_name="builder",
                    )
                ],
            )
        return True, "second", None, []

    with override_flags():
        first, response_dir = _run_plan(
            tmp_path,
            launch_plan,
            request_id="req-sibling-restart",
            agent_dispatcher=dispatcher,
        )
        assert first.admission_complete is False
        assert list_agent_holds_without_liveness() == []

        replay, _ = _run_plan(
            tmp_path,
            launch_plan,
            request_id="req-sibling-restart",
            agent_dispatcher=dispatcher,
        )
        assert replay.admission_complete is False
        assert list_agent_holds_without_liveness() == []
        marker = response_dir / "launch_admission" / "units" / "unit-2.hold.json"
        assert not marker.exists()

        _finish_agent_record(artifacts_dir, "completed")
        settled, _ = _run_plan(
            tmp_path,
            launch_plan,
            request_id="req-sibling-restart",
            agent_dispatcher=dispatcher,
        )
        assert settled.admission_complete is True

    holds = list_agent_holds_without_liveness()
    assert [hold["armer"]["key"] for hold in holds] == [
        "launch:req-sibling-restart/unit-2"
    ]


def test_skipped_sibling_hold_is_released(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    artifacts_dir = _add_agent_record("builder", pid=os.getpid())
    launch_plan = _plan(
        _agent_unit("unit-1"),
        _agent_unit(
            "unit-2",
            source_order=1,
            waits=_sibling_waits_on("unit-1"),
            condition=LaunchConditionWire(code=_code()),
            hold=HoldFieldsWire(future=True),
        ),
    )

    def dispatcher(
        unit: LaunchUnitWire, fingerprint: str
    ) -> tuple[bool, str | None, str | None, list[AgentLaunchResult]]:
        del fingerprint
        return (
            True,
            "builder",
            None,
            [
                AgentLaunchResult(
                    pid=os.getpid(),
                    workspace_num=1,
                    workspace_dir=str(tmp_path / "ws"),
                    output_path=str(tmp_path / "out.log"),
                    artifacts_dir=str(artifacts_dir),
                    agent_name="builder",
                )
            ],
        )

    def skipped(
        unit: LaunchUnitWire,
        waited: list[dict[str, object]],
        context: dict[str, object],
    ) -> tuple[str, str]:
        del unit, waited, context
        return "skipped", "predicate skipped"

    with override_flags():
        first, _ = _run_plan(
            tmp_path,
            launch_plan,
            request_id="req-sibling-skip",
            agent_dispatcher=dispatcher,
            condition_evaluator=skipped,
        )
        assert first.admission_complete is False
        assert list_agent_holds_without_liveness() == []

        _finish_agent_record(artifacts_dir, "completed")
        second, _ = _run_plan(
            tmp_path,
            launch_plan,
            request_id="req-sibling-skip",
            agent_dispatcher=dispatcher,
            condition_evaluator=skipped,
        )

    assert second.admission_complete is True
    assert list_agent_holds_without_liveness() == []


def test_sibling_hold_arm_failure_fails_only_that_unit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    artifacts_dir = _add_agent_record("builder", pid=os.getpid())
    launch_plan = _plan(
        _agent_unit("unit-1"),
        _agent_unit(
            "unit-2",
            source_order=1,
            waits=_sibling_waits_on("unit-1"),
            hold=HoldFieldsWire(future=True),
        ),
        _agent_unit("unit-3", source_order=2, waits=_sibling_waits_on("unit-1")),
    )

    def dispatcher(
        unit: LaunchUnitWire, fingerprint: str
    ) -> tuple[bool, str | None, str | None, list[AgentLaunchResult]]:
        del fingerprint
        if unit.logical_id == "unit-1":
            return (
                True,
                "builder",
                None,
                [
                    AgentLaunchResult(
                        pid=os.getpid(),
                        workspace_num=1,
                        workspace_dir=str(tmp_path / "ws"),
                        output_path=str(tmp_path / "out.log"),
                        artifacts_dir=str(artifacts_dir),
                        agent_name="builder",
                    )
                ],
            )
        return True, unit.logical_id, None, []

    from sase.agent import launch_admission_engine as engine_module
    from sase.agent import launch_hold as hold_module

    real_ensure = hold_module.ensure_unit_hold_armed

    def failing_ensure(
        root: Path, plan: object, request_id: str, logical_id: str
    ) -> bool:
        if logical_id == "unit-2":
            from sase.agent.launch_hold import LaunchHoldError

            raise LaunchHoldError("%hold: boom")
        return real_ensure(root, plan, request_id, logical_id)  # type: ignore[arg-type]

    with override_flags():
        first, _ = _run_plan(
            tmp_path,
            launch_plan,
            request_id="req-sibling-fail",
            agent_dispatcher=dispatcher,
        )
        assert first.admission_complete is False

        _finish_agent_record(artifacts_dir, "completed")
        with patch.object(
            engine_module, "ensure_unit_hold_armed", side_effect=failing_ensure
        ):
            second, response_dir = _run_plan(
                tmp_path,
                launch_plan,
                request_id="req-sibling-fail",
                agent_dispatcher=dispatcher,
            )

    assert second.admission_complete is True
    assert second.summary is not None
    assert second.summary.launch_errors == 1
    assert second.summary.launched == 2
    assert list_agent_holds_without_liveness() == []


def test_external_wait_hold_is_armed_up_front(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("sase_core_rs")
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    launch_plan = _plan(
        _agent_unit(
            "unit-1",
            waits=[WaitTargetWire(kind="agent", name="external-builder")],
            hold=HoldFieldsWire(future=True),
        )
    )

    with override_flags():
        blocked, response_dir = _run_plan(
            tmp_path, launch_plan, request_id="req-external-hold"
        )

    assert blocked.admission_complete is False
    holds = list_agent_holds_without_liveness()
    assert [hold["armer"]["key"] for hold in holds] == [
        "launch:req-external-hold/unit-1"
    ]
    marker = response_dir / "launch_admission" / "units" / "unit-1.hold.json"
    assert marker.is_file()
