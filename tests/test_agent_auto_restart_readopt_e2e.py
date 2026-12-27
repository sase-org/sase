"""Replay of 2026-12-27: a sase update tears a monitor handoff, end to end.

The monitor is real, and so are the torn dispatch, the held receipt, the
healer, host recovery, and the sweep. The healer runs in its own process and
exits, as its proc does, before the monitor it started has finished.
"""

from __future__ import annotations

import dataclasses
import json
import multiprocessing
from pathlib import Path
from typing import Any

import pytest

from sase.agent.auto_restart import ledger as ledger_mod
from sase.agent.auto_restart import sweep as sweep_mod
from sase.agent.auto_restart.healer import HealerTarget, heal_one
from sase.agent.staged_handoff import (
    read_adoption_receipt,
    read_staged_handoff,
    write_staged_handoff_response,
)
from sase.axe.run_agent_exec_staged import (
    StagedInlineContinuation,
    dispatch_completed_staged_handoff,
)
from sase.monitor.marker_files import read_monitor_marker_files
from sase.monitor.start_stage import stage_monitor
from tests._agent_auto_restart_healer_helpers import ok_probe_result, ok_quiescence
from tests._held_handoff_helpers import ERROR, read_json, settle_finalizers, write_json
from tests.monitor._fixtures import wait_for_done
from tests.monitor._start_stage import (
    sandbox_home as sandbox_home,
    stage_env,
    stage_request,
)
from tests.staged_handoff_acceptance_helpers import make_continuation
from tests.test_agent_auto_restart_readopt import _classify, _never


def _torn(*_args: object, **_kwargs: object) -> None:
    raise ImportError(ERROR.partition(": ")[2])


def _break_the_handoff(
    origin: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, cleanup: bool
) -> None:
    """Dispatch the staged monitor through a runner that an update tore."""
    write_staged_handoff_response(
        read_staged_handoff(str(origin))["staged_id"],  # type: ignore[index]
        "The turn's own answer.",
        artifacts_dir=str(origin),
    )
    with monkeypatch.context() as torn:
        torn.setattr(
            "sase.axe.run_agent_exec_staged_dispatch.finalizer_settlement_refusal",
            lambda *_args, **_kwargs: None,
        )
        torn.setattr("sase.monitor.start_stage.launch_from_persisted_payload", _torn)
        if cleanup:
            torn.setattr(
                "sase.monitor.start_stage_cleanup.cleanup_staged_monitor", _torn
            )
        ctx, state = make_continuation(tmp_path, origin)
        ctx = dataclasses.replace(
            ctx,  # type: ignore[type-var]
            agent_name="acme",
            agent_meta=read_json(origin / "agent_meta.json"),
        )
        continuation = StagedInlineContinuation(ctx=ctx, state=state)
        with pytest.raises(ImportError, match="cut_off_age_seconds"):
            dispatch_completed_staged_handoff(str(origin), continuation)


def _end_the_runner(origin: Path) -> None:
    """Record the failure and let the runner's process be gone."""
    write_json(origin / "finalizer_result.json", {"status": "success", "instances": []})
    write_json(
        origin / "agent_meta.json",
        {**read_json(origin / "agent_meta.json"), "pid": 2**22 + 1},
    )
    write_json(
        origin / "done.json",
        {
            "outcome": "failed",
            "error": ERROR,
            "traceback": ERROR,
            "finished_at": 1798339244.0,
            "failure_facts": {
                "schema_version": 1,
                "lifecycle_phase": "finalizing",
                "skew_suspect": True,
            },
            "recovery": {"state": "pending"},
        },
    )


def _heal_in_its_own_process(origin: Path) -> dict[str, Any]:
    receiver, sender = multiprocessing.Pipe(duplex=False)

    def healer() -> None:
        outcome = heal_one(
            HealerTarget(origin, "proj", "acme"),
            classify=_classify,
            check_quiescence=ok_quiescence,
            run_probe=lambda _modules, binding_checks: ok_probe_result(),
            plan_restart=_never,
            execute_restart=_never,
        )
        sender.send((outcome.action, outcome.reason_text))

    process = multiprocessing.get_context("fork").Process(target=healer)
    process.start()
    process.join(timeout=60)
    assert process.exitcode == 0
    action, reason = receiver.recv()
    return {"action": action, "reason": reason}


@pytest.mark.parametrize("cleanup_breaks_too", [False, True])
@pytest.mark.parametrize(
    ("exit_code", "settled"), [(0, "settled_ok"), (7, "settled_failed")]
)
def test_a_torn_monitor_handoff_starts_again_by_itself(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cleanup_breaks_too: bool,
    exit_code: int,
    settled: str,
) -> None:
    dirs = stage_env(tmp_path, monkeypatch)
    effect = tmp_path / "executions"
    go = tmp_path / "go"
    staged = stage_monitor(
        stage_request(
            tmp_path,
            command=(
                f"bash -c 'printf x >> {effect}; "
                f"until [ -e {go} ]; do sleep 0.05; done; exit {exit_code}'"
            ),
        )
    )
    dirs.append(staged.record.artifacts_dir)
    origin, member = Path(dirs[0]), staged.record.artifacts_dir

    _break_the_handoff(origin, tmp_path, monkeypatch, cleanup=cleanup_breaks_too)

    receipt = read_adoption_receipt(str(origin))
    assert receipt is not None and receipt["outcome"] == "handoff_not_adopted"
    assert "cut_off_age_seconds" in receipt["reason"]
    held = read_monitor_marker_files("proj", member)
    assert held is not None and (held.monitor_state, held.stage_held) == (
        "staged",
        True,
    )
    assert not effect.exists()

    _end_the_runner(origin)
    settle_finalizers(monkeypatch)
    outcome = _heal_in_its_own_process(origin)
    assert outcome["action"] == "readopted", outcome["reason"]

    # The healer is gone and its monitor still runs, no longer marked as held.
    running = read_monitor_marker_files("proj", member)
    assert running is not None and (running.monitor_state, running.stage_held) == (
        "running",
        False,
    )
    (stored,) = ledger_mod.iter_ledger_records()
    assert stored.record.launched_artifacts_dir == member
    assert sweep_mod._settle_launched_records() == 0

    go.touch()
    done = wait_for_done(member)
    assert done["outcome"] == "monitored"
    assert effect.read_text(encoding="utf-8") == "x"

    assert sweep_mod._settle_launched_records() == 1
    ledger_mod._clear_ledger_records_cache()
    (stored,) = ledger_mod.iter_ledger_records()
    assert stored.record.state == settled
    assert read_json(origin / "done.json")["outcome"] == "failed"
    assert json.loads((origin / "done.json").read_text())["recovery"]["state"] == (
        "readopted"
    )
