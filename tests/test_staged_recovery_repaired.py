"""Host recovery in ``repaired`` mode: the healer's one unattended attempt."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from sase.agent.staged_handoff import (
    STAGED_HANDOFF_RECEIPT_FILENAME,
    acquire_adoption_lock,
    read_adoption_receipt,
)
from sase.axe.run_agent_exec_staged_recovery import recover_staged_handoff
from tests._held_handoff_helpers import (
    OTHER_STAGED_ID,
    STAGED_ID,
    held_origin,
    read_json,
    settle_finalizers,
    write_json,
    write_receipt,
    write_successor,
)


def _repair(origin: Path, staged_id: str | None = STAGED_ID) -> Any:
    return recover_staged_handoff(
        str(origin), mode="repaired", expected_staged_id=staged_id
    )


def _stub_launch(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Replace the monitor launch; return the members it was asked to start."""
    from types import SimpleNamespace

    launched: list[str] = []

    def launch(member_dir: str, **_kwargs: Any) -> SimpleNamespace:
        launched.append(member_dir)
        return SimpleNamespace(monitor_id="m", artifacts_dir=member_dir)

    monkeypatch.setattr(
        "sase.monitor.start_stage_adopt.launch_from_persisted_payload", launch
    )
    return launched


def test_a_held_monitor_is_adopted_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    settle_finalizers(monkeypatch)
    launched = _stub_launch(monkeypatch)
    origin = held_origin(tmp_path)

    first = _repair(origin)
    again = _repair(origin)

    assert (first.adopted, first.already_adopted) == (True, False)
    assert first.destination["member_artifacts_dir"] == launched[0]
    assert (again.adopted, again.already_adopted) == (True, True)
    assert len(launched) == 1


@pytest.mark.parametrize(
    ("case", "action", "reason"),
    [
        ("live-runner", "hold", "proven-dead"),
        ("no-pid", "hold", "proven-dead"),
        ("unsettled", "hold", "settlement"),
        ("killed", "refuse", "kill"),
        ("absent-receipt", "hold", "held receipt"),
        ("newer-failure", "hold", "no longer start again"),
        ("other-stage", "refuse", "different handoff"),
        ("no-stage-id", "refuse", "staged id"),
        ("canceled", "refuse", "canceled by a person"),
        ("busy", "hold", "adoption lock"),
    ],
)
def test_everything_else_holds_and_leaves_the_receipt_alone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    action: str,
    reason: str,
) -> None:
    if case != "unsettled":
        settle_finalizers(monkeypatch)
    launched = _stub_launch(monkeypatch)
    origin = held_origin(tmp_path, pid=os.getpid() if case == "live-runner" else 2**30)
    meta_path = origin / "agent_meta.json"
    receipt = origin / STAGED_HANDOFF_RECEIPT_FILENAME
    if case == "live-runner":
        monkeypatch.setattr(
            "sase.core.process_identity.process_identity_matches", lambda *_: True
        )
    elif case == "no-pid":
        meta = read_json(meta_path)
        del meta["pid"]
        write_json(meta_path, meta)
    elif case == "unsettled":
        (origin / "finalizer_result.json").unlink()
    elif case == "killed":
        write_json(meta_path, {**read_json(meta_path), "handoff_protocol": "killed"})
    elif case == "absent-receipt":
        receipt.unlink()
    elif case == "newer-failure":
        write_receipt(origin, reason="staged monitor launch failed: disk full")
    elif case == "canceled":
        from types import SimpleNamespace

        monkeypatch.setattr(
            "sase.axe.run_agent_exec_staged_recovery.canceled_start",
            lambda _dir: SimpleNamespace(reason="canceled by a person"),
        )
    settled: list[str] = []
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_recovery._settle_failed_automatic_origin",
        settled.append,
    )
    before = receipt.read_text(encoding="utf-8") if receipt.exists() else None

    if case == "busy":
        with acquire_adoption_lock(origin):
            result = _repair(origin)
    else:
        expected = {"other-stage": OTHER_STAGED_ID, "no-stage-id": None}
        result = _repair(origin, expected.get(case, STAGED_ID))

    assert not result.adopted
    assert result.action == action
    assert reason in str(result.reason)
    assert launched == []
    assert settled == [], "a repaired hold must not settle the stage as inactive"
    after = receipt.read_text(encoding="utf-8") if receipt.exists() else None
    assert after == before


def test_a_delivery_reaches_its_recorded_successor_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.axe.run_agent_successor_types import SuccessorDeliveryResult

    settle_finalizers(monkeypatch)
    origin = held_origin(tmp_path, "pipe")
    child = write_successor(tmp_path, origin)
    modes: list[str | None] = []

    def deliver(
        _origin: str, _staged_id: str, *, recovery_mode: str | None = None
    ) -> SuccessorDeliveryResult:
        modes.append(recovery_mode)
        return SuccessorDeliveryResult("submitted", "held-handoff--1", str(child))

    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_recovery_deliver."
        "deliver_staged_successor_detached",
        deliver,
    )

    result = _repair(origin)

    assert result.adopted
    assert result.destination["successor_artifacts_dir"] == str(child)
    assert modes == ["repaired"]
    receipt = read_adoption_receipt(str(origin))
    assert receipt is not None and receipt["outcome"] == "adopted"


def test_delivery_never_waits_for_a_busy_lock(tmp_path: Path) -> None:
    from sase.axe.run_agent_successor_delivery import (
        deliver_staged_successor_detached,
    )

    origin = held_origin(tmp_path, "pipe")
    write_successor(tmp_path, origin)

    with acquire_adoption_lock(origin):
        result = deliver_staged_successor_detached(
            str(origin), STAGED_ID, recovery_mode="repaired"
        )

    assert result.state == "held"
    assert "busy" in str(result.reason)
    record = json.loads((origin / ".sase_handoff_successor.json").read_text())
    assert record["delivery_state"] == "prepared"
