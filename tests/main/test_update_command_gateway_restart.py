"""``sase update`` restarts a running gateway as well as the scheduler."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import sase.dev_update.journal as journal_mod
import sase.main.update_handler_mode_switch as mode_switch_handler
import sase.main.update_restart as update_restart_mod
from sase.dev_update.models import DevUpdatePlan, DevUpdateResult
from sase.main.update_handler import handle_update_command
from sase.main.update_types import UPDATE_JSON_SCHEMA_VERSION
from sase.mode_switch.models import ModeSwitchResult, SwitchPlan
from sase.service.actions import ServiceProcActionError, ServiceProcActionOutcome
from sase.uv_tool.runner import UvChangeSet, parse_uv_output
from tests.main.update_command_helpers import (
    _DEV_RECEIPT,
    _UPGRADE_OUTPUT,
    _args,
    _console,
    _dev_plan,
    _dev_result,
    _install,
    _inventory,
    _record,
    _text,
    _versions,
)

_GATEWAY_RESTARTED = {
    "attempted": True,
    "message": "service proc gateway restarted: pid 311 -> pid 322",
    "reason": None,
    "status": "restarted",
}
_GATEWAY_NOT_RUNNING = {
    "attempted": False,
    "message": "",
    "reason": "gateway is not running",
    "status": "skipped_not_running",
}


def _row(
    name: str, *, pid: int | None, state: str = "running", desired: str = "running"
) -> SimpleNamespace:
    return SimpleNamespace(name=name, pid=pid, state=state, desired=desired)


class _FakeService:
    """Service host stand-in recording status reads and restart requests."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.rows = [_row("scheduler", pid=111), _row("gateway", pid=311)]
        self.new_pids = {"scheduler": 122, "gateway": 322}
        self.events: list[str] = []
        self.sources: list[str | None] = []
        self.confirms = True
        self.request_error: Exception | None = None
        self.status_error: Exception | None = None
        monkeypatch.setattr(update_restart_mod, "current_service_status", self._status)
        monkeypatch.setattr(update_restart_mod, "restart_service_proc", self._restart)
        monkeypatch.setattr(
            update_restart_mod, "wait_for_service_proc_request", self._wait
        )

    @property
    def requests(self) -> list[str]:
        prefix = "restart:"
        return [e.removeprefix(prefix) for e in self.events if e.startswith(prefix)]

    def _status(self) -> SimpleNamespace:
        self.events.append("status")
        if self.status_error is not None:
            raise self.status_error
        return SimpleNamespace(procs=self.rows)

    def _restart(
        self, name: str, *, actor: str, reason: str | None = None
    ) -> ServiceProcActionOutcome:
        assert actor == "cli"
        self.events.append(f"restart:{name}")
        self.sources.append(reason)
        if self.request_error is not None:
            raise self.request_error
        return ServiceProcActionOutcome(
            action="restart",
            name=name,
            mutations=(),
            nudged=True,
            message=f"requested service proc {name} restart",
            generation=7,
        )

    def _wait(
        self, name: str, generation: int, *, timeout: float, poll: float = 0.2
    ) -> SimpleNamespace | None:
        assert generation == 7
        if not self.confirms:
            return None
        return SimpleNamespace(outcome="restarted", pid=self.new_pids[name], error=None)


@pytest.fixture
def service(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _FakeService:
    monkeypatch.setattr(
        journal_mod, "DEV_UPDATE_JOURNAL", str(tmp_path / "journal.jsonl")
    )
    return _FakeService(monkeypatch)


def _managed_update(
    tmp_path: Path,
    *,
    scheduler_running: bool = False,
    output: str = _UPGRADE_OUTPUT,
    on_run: Callable[[], None] = lambda: None,
    **kwargs: Any,
) -> int:
    def _run(_argv: list[str]) -> UvChangeSet:
        on_run()
        return parse_uv_output(output)

    return handle_update_command(
        _args(json=kwargs.pop("json", False), quiet=kwargs.pop("quiet", False)),
        probe_fn=lambda: _install(tmp_path),
        run_fn=_run,
        scheduler_running_fn=lambda: scheduler_running,
        version_fn=_versions,
        clock=lambda: 0.0,
        **kwargs,
    )


def _mode_switch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    on_execute: Callable[[], None] = lambda: None,
    **kwargs: Any,
) -> int:
    plan = SwitchPlan(
        current_mode="managed",
        target_mode="dev",
        dev_root=str(tmp_path / "dev"),
        packages=(),
        commands=(),
    )

    def _execute(_plan: SwitchPlan, **_kwargs: Any) -> ModeSwitchResult:
        on_execute()
        return ModeSwitchResult(plan=plan, changed=True, outcomes=(), commands=())

    monkeypatch.setattr(mode_switch_handler, "plan_mode_switch", lambda *_a, **_k: plan)
    monkeypatch.setattr(mode_switch_handler, "execute_mode_switch", _execute)
    return handle_update_command(
        _args(to="dev", yes=True, json=kwargs.pop("json", False)),
        probe_fn=lambda: _install(tmp_path),
        scheduler_running_fn=lambda: False,
        config_fn=dict,
        clock=lambda: 0.0,
        **kwargs,
    )


def _failed_bindings_update(tmp_path: Path, *, run_failed: bool, **kwargs: Any) -> int:
    host = _record("sase", role="host", source_root="/home/u/sase")

    def _execute(plan: DevUpdatePlan, *, run: Any) -> DevUpdateResult:
        result = _dev_result(plan)
        status = "failed" if run_failed else "updated"
        return replace(
            result,
            outcomes=tuple(replace(o, status=status) for o in result.outcomes),
            core_bindings_verified=False,
        )

    return handle_update_command(
        _args(json=kwargs.pop("json", False)),
        probe_fn=lambda: _install(tmp_path, _DEV_RECEIPT),
        inventory_fn=lambda: _inventory(host),
        plan_dev_update_fn=lambda records, **_kwargs: _dev_plan(*records),
        execute_dev_update_fn=_execute,
        scheduler_running_fn=lambda: True,
        version_fn=_versions,
        clock=lambda: 0.0,
        **kwargs,
    )


def test_update_restarts_scheduler_then_gateway(
    tmp_path: Path, service: _FakeService
) -> None:
    out = _console()

    assert _managed_update(tmp_path, scheduler_running=True, console=out) == 0

    assert service.requests == ["scheduler", "gateway"]
    assert service.sources == ["sase update", "sase update"]
    text = _text(out)
    assert "service proc scheduler restarted: pid 111 -> pid 122" in text
    assert "Gateway Restart" in text
    assert "service proc gateway restarted: pid 311 -> pid 322" in text


def test_update_restarts_gateway_when_scheduler_is_stopped(
    tmp_path: Path, service: _FakeService, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _managed_update(tmp_path, json=True) == 0

    assert service.requests == ["gateway"]
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == UPDATE_JSON_SCHEMA_VERSION == 4
    assert payload["restart"]["status"] == "skipped_not_running"
    assert payload["gateway_restart"] == _GATEWAY_RESTARTED


@pytest.mark.parametrize(
    "gateway",
    [
        pytest.param(
            _row("gateway", pid=None, state="stopped", desired="stopped"), id="stopped"
        ),
        pytest.param(
            _row("gateway", pid=None, state="disabled", desired="stopped"),
            id="disabled",
        ),
        pytest.param(
            _row("gateway", pid=311, state="running", desired="stopped"),
            id="winding-down",
        ),
        pytest.param(
            _row("gateway", pid=None, state="backoff", desired="running"), id="backoff"
        ),
        pytest.param(None, id="not-configured"),
    ],
)
def test_update_leaves_a_gateway_that_is_not_running_alone(
    tmp_path: Path,
    service: _FakeService,
    capsys: pytest.CaptureFixture[str],
    gateway: SimpleNamespace | None,
) -> None:
    service.rows = [_row("scheduler", pid=111), *([gateway] if gateway else [])]
    out = _console()

    assert _managed_update(tmp_path, scheduler_running=True, console=out) == 0
    assert "Gateway Restart" not in _text(out)
    assert _managed_update(tmp_path, scheduler_running=True, json=True) == 0

    assert service.requests == ["scheduler", "scheduler"]
    payload = json.loads(capsys.readouterr().out)
    assert payload["restart"]["status"] == "restarted"
    assert payload["gateway_restart"] == _GATEWAY_NOT_RUNNING


def test_unchanged_update_does_not_restart_the_gateway(
    tmp_path: Path, service: _FakeService, capsys: pytest.CaptureFixture[str]
) -> None:
    code = _managed_update(
        tmp_path, scheduler_running=True, output="Nothing to upgrade\n", json=True
    )

    assert code == 0
    assert service.requests == []
    payload = json.loads(capsys.readouterr().out)
    assert payload["gateway_restart"] == {
        "attempted": False,
        "message": "",
        "reason": "no code changed",
        "status": "skipped_no_change",
    }


@pytest.mark.parametrize(("run_failed", "exit_code"), [(True, 1), (False, 0)])
def test_failed_bindings_check_skips_the_gateway_restart(
    tmp_path: Path,
    service: _FakeService,
    capsys: pytest.CaptureFixture[str],
    run_failed: bool,
    exit_code: int,
) -> None:
    out = _console()

    code = _failed_bindings_update(tmp_path, run_failed=run_failed, json=True)
    assert code == exit_code
    payload = json.loads(capsys.readouterr().out)
    code = _failed_bindings_update(
        tmp_path, run_failed=run_failed, console=out, err_console=_console()
    )
    assert code == exit_code

    assert service.requests == []
    assert payload["gateway_restart"]["attempted"] is False
    assert payload["gateway_restart"]["status"] == "skipped_core_bindings"
    assert "sase-core-rs" in payload["gateway_restart"]["reason"]
    assert "Gateway restart skipped because sase-core-rs" in _text(out)


def test_unconfirmed_gateway_restart_is_a_warning(
    tmp_path: Path, service: _FakeService, capsys: pytest.CaptureFixture[str]
) -> None:
    service.confirms = False
    out = _console()

    assert _managed_update(tmp_path, quiet=True, console=out) == 0
    assert _managed_update(tmp_path, json=True) == 0

    line = next(li for li in _text(out).splitlines() if "gateway" in li)
    assert line.startswith("⚠ requested service proc gateway restart")
    assert "did not confirm within" in _text(out)
    payload = json.loads(capsys.readouterr().out)
    assert payload["gateway_restart"]["attempted"] is True
    assert payload["gateway_restart"]["status"] == "unconfirmed"


@pytest.mark.parametrize(
    "error", [ServiceProcActionError("proc is unavailable"), RuntimeError("locked")]
)
def test_failed_gateway_request_never_fails_the_update(
    tmp_path: Path,
    service: _FakeService,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    service.request_error = error

    assert _managed_update(tmp_path, json=True) == 0

    restart = json.loads(capsys.readouterr().out)["gateway_restart"]
    assert (restart["attempted"], restart["status"]) == (True, "failed")
    assert str(error) in restart["message"]


def test_unreadable_service_status_never_fails_the_update(
    tmp_path: Path, service: _FakeService, capsys: pytest.CaptureFixture[str]
) -> None:
    service.status_error = RuntimeError("state is damaged")

    assert _managed_update(tmp_path, json=True) == 0

    assert service.requests == []
    assert json.loads(capsys.readouterr().out)["gateway_restart"] == {
        "attempted": False,
        "message": "could not check gateway status: state is damaged",
        "reason": None,
        "status": "failed",
    }


def test_mode_switch_restarts_the_gateway(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    service: _FakeService,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = _console()

    assert _mode_switch(tmp_path, monkeypatch, json=True) == 0
    assert _mode_switch(tmp_path, monkeypatch, console=out) == 0

    assert service.requests == ["gateway", "gateway"]
    assert service.sources == ["sase update mode switch"] * 2
    payload = json.loads(capsys.readouterr().out)
    assert payload["schema_version"] == UPDATE_JSON_SCHEMA_VERSION == 4
    assert payload["restart"]["status"] == "skipped_not_running"
    assert payload["gateway_restart"] == _GATEWAY_RESTARTED
    assert "service proc gateway restarted: pid 311 -> pid 322" in _text(out)


def test_other_restart_callers_still_leave_the_gateway_alone(
    service: _FakeService,
) -> None:
    """Plugin installs and feature flags restart only the scheduler."""
    restart = update_restart_mod.restart_after_update(
        changed=True, scheduler_running_fn=lambda: True, source="sase plugin change"
    )

    assert restart.status == "restarted"
    assert service.requests == ["scheduler"]


def test_both_paths_load_the_restart_code_before_the_swap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, service: _FakeService
) -> None:
    def _swap() -> None:
        service.events.append("swap")

    expected = ["status", "swap", "status", "restart:gateway"]

    assert _managed_update(tmp_path, on_run=_swap, console=_console()) == 0
    assert service.events == expected
    service.events.clear()
    assert (
        _mode_switch(tmp_path, monkeypatch, on_execute=_swap, console=_console()) == 0
    )
    assert service.events == expected


_LATE_IMPORT_PROBE = """
import dataclasses, json, os, sys
import sase.main.update_handler
from sase.main import update_restart

update_restart.preload_restart_path()
loaded = set(sys.modules)
real_status = update_restart.current_service_status


def running_gateway():
    snapshot = real_status()
    procs = tuple(
        dataclasses.replace(row, state="running", desired="running", pid=os.getpid())
        if row.name == "gateway"
        else row
        for row in snapshot.procs
    )
    return dataclasses.replace(snapshot, procs=procs)


update_restart.current_service_status = running_gateway
restart = update_restart.restart_gateway_after_update(changed=True, timeout=0)
update_restart.wait_for_service_proc_request("gateway", 1, timeout=0)
late = sorted(set(sys.modules) - loaded)
print(json.dumps({"attempted": restart.attempted, "late": late}))
"""


def test_gateway_restart_imports_nothing_after_the_preload(tmp_path: Path) -> None:
    """A late import could load half-swapped code, so prove there is none."""
    home = tmp_path / "home"
    home.mkdir()
    result = subprocess.run(
        [sys.executable, "-c", _LATE_IMPORT_PROBE],
        env={**os.environ, "HOME": str(home), "SASE_HOME": str(home / ".sase")},
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )

    assert json.loads(result.stdout.splitlines()[-1]) == {"attempted": True, "late": []}
