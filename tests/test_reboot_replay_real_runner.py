"""The real runner comes back after a restart, and goes on with its wait."""

from __future__ import annotations

import importlib.util
import json
import os
import signal
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from sase.agent.process_tree import process_is_running
from sase.axe import run_agent_runner
from sase.core.process_identity import current_boot_id, process_identity_token
from sase.reboot.replay import bring_back
from sase.reboot.scan import scan_for_cut_off_agents
from sase.reboot.store import RebootStore
from sase.running_field import get_claimed_workspaces
from tests._reboot_helpers import Machine, change_json
from tests._runner_start_helpers import LaunchRig

_EARLIER_BOOT = "the-boot-before"


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[LaunchRig]:
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    yield LaunchRig(tmp_path, monkeypatch)


def _meta(turn: Path) -> dict[str, Any]:
    return json.loads((turn / "agent_meta.json").read_text(encoding="utf-8"))


def _wait_until(condition: Callable[[], object], output: Path) -> None:
    deadline = time.monotonic() + 45
    while not condition():
        text = output.read_text(encoding="utf-8") if output.exists() else ""
        assert time.monotonic() < deadline, text
        time.sleep(0.05)  # sase-test-wait: polls a real runner process


def _restart_machine(monkeypatch: pytest.MonkeyPatch, turn: Path) -> RebootStore:
    """Make the boot that really runs the one after the agent's.

    The runner of the return reads the boot from the kernel, like the real one.
    """
    with monkeypatch.context() as patch:
        before = Machine(patch, now=time.time() - 86_400)
        before.restart(_EARLIER_BOOT, after=0)
    ticks = _meta(turn)["process_identity"].rpartition(":")[2]
    change_json(
        turn / "agent_meta.json",
        lambda meta: meta.update(process_identity=f"{_EARLIER_BOOT}:{ticks}"),
    )
    store = RebootStore(host="athena")
    assert scan_for_cut_off_agents(store, seconds=60).complete
    return store


@pytest.mark.parametrize("home", [False, True])
def test_the_runner_waits_again_as_the_same_agent(
    rig: LaunchRig, monkeypatch: pytest.MonkeyPatch, home: bool
) -> None:
    launched = rig.launch(
        "%id:worker\n%wait:nobody\nDo the work.",
        home=home,
        extra_env={"SASE_LAUNCH_SUBMITTED_AT": "2026-12-26T12:00:00+00:00"},
    )
    turn, output = Path(launched.artifacts_dir), Path(launched.output_path)
    before = _meta(turn)
    with output.open("a", encoding="utf-8") as stream:
        stream.write("written before the restart\n")
    rig.lose_temporary_storage()
    _wait_until(lambda: not process_is_running(launched.pid), output)
    store = _restart_machine(monkeypatch, turn)
    spec = importlib.util.find_spec("sase.axe.run_agent_runner")
    assert spec is not None and spec.origin is not None
    script = spec.origin
    monkeypatch.setattr("sase.agent.launch_spawn._get_runner_script", lambda: script)

    result = bring_back(store, str(turn), seconds=45)

    after = _meta(turn)
    try:
        assert result.outcome == "back", (result, output.read_text(encoding="utf-8"))
        _wait_until((turn / "waiting.json").exists, output)
        after = _meta(turn)
        assert after["pid"] != launched.pid
        assert after["process_identity"] == process_identity_token(after["pid"])
        assert after["process_identity"].startswith(f"{current_boot_id()}:")
        for name in ("name", "model", "launch_submitted_at", "runner_start_id"):
            assert after[name] == before[name], name
        assert "run_started_at" not in after
        state = json.loads((turn / "workflow_state.json").read_text(encoding="utf-8"))
        assert state["pid"] == after["pid"]
        wait = json.loads((turn / "waiting.json").read_text(encoding="utf-8"))
        assert wait["waiting_for"] == ["nobody"]
        project = "home" if home else "proj"
        claims = get_claimed_workspaces(rig.project_file(project))
        assert [claim.pid for claim in claims] == ([] if home else [after["pid"]])
        assert "written before the restart" in output.read_text(encoding="utf-8")
        # It can wait through the next restart as well.
        assert not (turn / "done.json").exists()
    finally:
        if process_is_running(after["pid"]) and after["pid"] != launched.pid:
            os.kill(after["pid"], signal.SIGKILL)
            _wait_until(lambda: not process_is_running(after["pid"]), output)


@pytest.mark.parametrize(("is_return", "is_stopped"), [(True, True), (False, False)])
def test_a_stop_that_could_not_reach_the_returning_runner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    is_return: bool,
    is_stopped: bool,
) -> None:
    from types import SimpleNamespace

    from sase.agent._user_kill_intent import write_user_kill_intent

    went_on = []
    state: Any = SimpleNamespace(artifacts_dir=str(tmp_path), is_return=is_return)

    def boot(_state: object) -> object:
        # The stop came while the turn still named the process before this one.
        assert write_user_kill_intent(tmp_path, pid=1, source="test")
        return SimpleNamespace(info=SimpleNamespace(wait_until=None))

    monkeypatch.setattr(run_agent_runner, "bootstrap_agent_run", boot)
    monkeypatch.setattr(
        run_agent_runner,
        "admit_bootstrapped_agent",
        lambda *_args, **_kwargs: went_on.append(True),
    )
    if is_stopped:
        with pytest.raises(SystemExit) as stopped:
            run_agent_runner._run_agent(state)
        assert stopped.value.code == 128 + signal.SIGTERM
    else:
        run_agent_runner._run_agent(state)
    assert bool(went_on) is not is_stopped
