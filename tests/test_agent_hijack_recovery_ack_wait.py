"""Liveness-aware successor confirmation in the recovery executor (ack-wait)."""

from __future__ import annotations

import dataclasses
import os
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.agent.hijack.recover_common import RecoveryDeps
from sase.agent.hijack.recovery_successor import read_recovery_ack
from tests._agent_hijack_recover_helpers import (
    Flow,
    record as make_record,
    spawned,
    write_done,
)


def _base(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, **kwargs: Any) -> Flow:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir(exist_ok=True)
    write_done(artifacts / "done.json")
    successor_dir = tmp_path / "succ"
    successor_dir.mkdir(exist_ok=True)
    return Flow(monkeypatch, make_record(artifacts), successor_dir, **kwargs)


def _fake_clock(monkeypatch: pytest.MonkeyPatch) -> tuple[list[float], Any]:
    now = [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: now[0])

    def advance(seconds: float) -> None:
        now[0] += float(seconds)

    return now, advance


class TestLivenessAwareAckWait:
    def test_default_ack_wait_ceiling_is_180(self) -> None:
        assert RecoveryDeps().settle_timeout_seconds == 180.0
        assert RecoveryDeps().settle_poll_seconds == 0.5

    def test_late_ack_settles_before_ceiling(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        flow = _base(monkeypatch, tmp_path, spawn=spawned(4242, tmp_path / "succ"))
        now, advance = _fake_clock(monkeypatch)

        def gated_reader(artifacts_dir: str) -> Any:
            if now[0] < 30.0:
                return None
            return read_recovery_ack(artifacts_dir)

        deps = dataclasses.replace(
            flow.deps(),
            read_ack=gated_reader,
            sleep=advance,
            settle_timeout_seconds=180.0,
            settle_poll_seconds=0.5,
            successor_alive=lambda pid, token: True,
        )
        result = flow.recover(deps=deps)
        assert result.kind == "launched"
        assert now[0] >= 30.0
        assert flow.ledger.current["state"] == "resolved"

    def test_exited_successor_rolls_back_to_held(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        flow = _base(
            monkeypatch,
            tmp_path,
            spawn=spawned(4242, tmp_path / "succ"),
            evidence={},
        )
        deps = dataclasses.replace(
            flow.deps(), successor_alive=lambda pid, token: False
        )
        result = flow.recover(deps=deps)
        assert result.kind == "error"
        assert result.detail["code"] == "ack_missing"
        assert flow.ledger.current["state"] == "held"
        assert flow.terminated == [4242]

    def test_exited_successor_with_reaped_child_returns_to_held(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        import sase.agent._user_kill_tree as kill_tree

        flow = _base(
            monkeypatch,
            tmp_path,
            spawn=spawned(4242, tmp_path / "succ"),
            evidence={},
        )
        monkeypatch.setattr(
            kill_tree,
            "terminate_agent_processes",
            lambda *args, **kwargs: SimpleNamespace(
                status="killed", success=True, survivors=[], error=None
            ),
        )
        monkeypatch.setattr(os, "waitpid", lambda pid, options: (pid, 0))
        import sase.agent.process_tree as process_tree

        monkeypatch.setattr(process_tree, "read_process_row", lambda pid: None)
        deps = dataclasses.replace(flow.deps(), successor_alive=None)
        deps.terminate_successor = None
        result = flow.recover(deps=deps)
        assert result.kind == "error"
        assert result.detail["code"] == "ack_missing"
        assert result.detail["termination"]["verified_dead"] is True
        assert flow.ledger.current["state"] == "held"

    def test_live_successor_at_ceiling_retains_without_terminate(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        flow = _base(
            monkeypatch,
            tmp_path,
            spawn=spawned(4242, tmp_path / "succ"),
            evidence={},
        )
        now, advance = _fake_clock(monkeypatch)
        deps = dataclasses.replace(
            flow.deps(),
            sleep=advance,
            settle_timeout_seconds=180.0,
            settle_poll_seconds=0.5,
            successor_alive=lambda pid, token: True,
        )
        result = flow.recover(deps=deps)
        assert result.kind == "queued"
        assert result.detail["code"] == "ack_pending"
        assert result.detail["launch_stage"] == "prepared"
        assert "still booting" in (result.message or "")
        assert flow.terminated == []
        assert flow.ledger.current["state"] == "resolving"
        assert flow.ledger.current["successor_pid"] == 4242
        assert flow.ledger.current["successor_artifacts_dir"] == str(tmp_path / "succ")
        assert flow.ledger.current["successor_process_identity_token"] == (
            "process-token-4242"
        )
        assert now[0] >= 180.0

    def test_successor_evidence_persisted_before_ack_wait(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        flow = _base(monkeypatch, tmp_path, spawn=spawned(4242, tmp_path / "succ"))
        seen: dict[str, Any] = {}

        def spy_reader(artifacts_dir: str) -> Any:
            if "checked" not in seen:
                seen["checked"] = True
                current = flow.ledger.current
                seen["pid"] = current.get("successor_pid")
                seen["dir"] = current.get("successor_artifacts_dir")
                seen["token"] = current.get("successor_process_identity_token")
            return read_recovery_ack(artifacts_dir)

        deps = dataclasses.replace(flow.deps(), read_ack=spy_reader)
        result = flow.recover(deps=deps)
        assert result.kind == "launched"
        assert seen["pid"] == 4242
        assert seen["dir"] == str(tmp_path / "succ")
        assert seen["token"] == "process-token-4242"

    def test_ack_pending_default_message_names_booting_successor(self) -> None:
        from sase.agent.hijack.recover_common import RecoveryResult
        from sase.agents._recover_render import default_result_message
        from sase.ops.commands._agent_persist_recover import (
            _default_message,
        )

        result = RecoveryResult(
            kind="queued",
            successor="acme--4",
            detail={"code": "ack_pending"},
        )
        assert "still booting" in default_result_message(result)
        assert "still booting" in _default_message(result)
        plain = RecoveryResult(kind="queued", detail={})
        assert "still booting" not in default_result_message(plain)
        assert "still booting" not in _default_message(plain)


class TestDefaultTerminateSuccessor:
    def _patch_kill(self, monkeypatch: pytest.MonkeyPatch, **kwargs: Any) -> None:
        import sase.agent._user_kill_tree as kill_tree

        status = kwargs.get("status", "force_killed")
        monkeypatch.setattr(
            kill_tree,
            "terminate_agent_processes",
            lambda *args, **kwargs: SimpleNamespace(
                status=status, success=True, survivors=[], error=None
            ),
        )

    def test_zombie_child_verifies_dead(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import sase.agent.process_tree as process_tree
        from sase.agent.hijack._recover_confirm_rollback import (
            _default_terminate_successor,
        )

        self._patch_kill(monkeypatch)

        def _no_child(pid: int, options: int) -> tuple[int, int]:
            raise ChildProcessError(10, "No child processes")

        monkeypatch.setattr(os, "waitpid", _no_child)
        monkeypatch.setattr(
            process_tree,
            "read_process_row",
            lambda pid: SimpleNamespace(is_dead=True),
        )
        monkeypatch.setattr(
            "sase.agent.hijack._recover_confirm_rollback.process_identity_token",
            lambda pid: "token-1",
        )
        outcome = _default_terminate_successor(4242, None, "token-1")
        assert outcome["verified_dead"] is True

    def test_reaped_child_verifies_dead(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import sase.agent.process_tree as process_tree
        from sase.agent.hijack._recover_confirm_rollback import (
            _default_terminate_successor,
        )

        self._patch_kill(monkeypatch, status="killed")
        monkeypatch.setattr(os, "waitpid", lambda pid, options: (pid, 0))
        monkeypatch.setattr(process_tree, "read_process_row", lambda pid: None)
        monkeypatch.setattr(
            "sase.agent.hijack._recover_confirm_rollback.process_identity_token",
            lambda pid: None,
        )
        outcome = _default_terminate_successor(4242, None, "token-1")
        assert outcome["verified_dead"] is True
        assert outcome["reaped"] is True

    def test_recycled_pid_still_refused(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from sase.agent.hijack._recover_confirm_rollback import (
            _default_terminate_successor,
        )

        monkeypatch.setattr(
            "sase.agent.hijack._recover_confirm_rollback.process_identity_token",
            lambda pid: "token-2",
        )
        outcome = _default_terminate_successor(4242, None, "token-1")
        assert outcome == {"verified_dead": False, "state": "pid_recycled"}

    def test_missing_identity_still_refused(self) -> None:
        from sase.agent.hijack._recover_confirm_rollback import (
            _default_terminate_successor,
        )

        outcome = _default_terminate_successor(4242, None, None)
        assert outcome == {"verified_dead": False, "state": "identity_missing"}
