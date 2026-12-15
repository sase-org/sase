"""Tests for Lumberjack lifecycle and status updates."""

import os
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from rich.text import Text

from sase.axe._config_targets import project_targets_fingerprint
from sase.axe.chop_runner_types import ChopRunOutcome
from sase.axe.config import AxeConfig, ChopConfig, LumberjackConfig
from sase.axe.lumberjack import Lumberjack
from sase.axe.routine_cadence import read_last_tick_at
from sase.axe.state import lumberjack_state_dir
from tests._project_display_case import ProjectDisplayCase

pytest_plugins = ("tests._axe_lumberjack_fixtures",)


def test_lumberjack_with_query(
    temp_state_dir: Path, lumberjack_config: LumberjackConfig
) -> None:
    """Test that Lumberjack accepts a parseable query and forwards it to the check runner."""
    config = AxeConfig(query='"test"')
    lumberjack = Lumberjack("test_lumberjack", lumberjack_config, config)
    assert lumberjack._check_runner.query == '"test"'


def test_update_status_writes_file(
    temp_state_dir: Path, lumberjack_config: LumberjackConfig, axe_config: AxeConfig
) -> None:
    """Test that _update_status writes a status file."""
    lumberjack = Lumberjack("test_lumberjack", lumberjack_config, axe_config)
    lumberjack._update_status()

    from sase.axe.state import read_lumberjack_status

    status = read_lumberjack_status("test_lumberjack")
    assert status is not None
    assert status.name == "test_lumberjack"
    assert status.pid == os.getpid()
    assert status.status == "running"
    assert status.interval == 10


def test_update_metrics_writes_file(
    temp_state_dir: Path, lumberjack_config: LumberjackConfig, axe_config: AxeConfig
) -> None:
    """Test that _update_metrics writes a metrics file."""
    lumberjack = Lumberjack("test_lumberjack", lumberjack_config, axe_config)
    lumberjack._metrics.cycles_run = 5
    lumberjack._metrics.chops_executed = 15
    lumberjack._update_metrics()

    from sase.axe.state import read_lumberjack_metrics

    metrics = read_lumberjack_metrics("test_lumberjack")
    assert metrics is not None
    assert metrics.cycles_run == 5
    assert metrics.chops_executed == 15


def test_handle_shutdown_sets_running_false(
    temp_state_dir: Path, lumberjack_config: LumberjackConfig, axe_config: AxeConfig
) -> None:
    """Test that SIGTERM handler sets _running to False."""
    lumberjack = Lumberjack("test_lumberjack", lumberjack_config, axe_config)
    assert lumberjack._running is True
    lumberjack._handle_shutdown(15, None)
    assert lumberjack._running is False


def test_log_flush_respects_axe_log_cap(
    temp_state_dir: Path,
    lumberjack_config: LumberjackConfig,
    axe_config: AxeConfig,
) -> None:
    """Repeated aggregate logs cannot grow beyond configured cap."""
    axe_config.lumberjack_log_max_bytes = 256
    lumberjack = Lumberjack("test_lumberjack", lumberjack_config, axe_config)

    for i in range(30):
        lumberjack._log(f"line {i} " + ("x" * 40))

    log_path = (
        temp_state_dir / "lumberjacks" / "test_lumberjack" / "logs" / "output.log"
    )
    data = log_path.read_text()
    assert log_path.stat().st_size <= 256
    assert "29" in data


def test_log_projects_changespec_names_but_preserves_paths(
    temp_state_dir: Path,
    lumberjack_config: LumberjackConfig,
    axe_config: AxeConfig,
    monkeypatch: pytest.MonkeyPatch,
    project_display_case: ProjectDisplayCase,
) -> None:
    monkeypatch.setattr(
        "sase._project_display_labels.cached_project_display_snapshot",
        lambda _projects_root=None: project_display_case.snapshot,
    )
    lumberjack = Lumberjack("test_lumberjack", lumberjack_config, axe_config)
    canonical_path = f"/tmp/{project_display_case.project_key}/result.json"

    lumberjack._log(f"* {project_display_case.patch_key}: wrote {canonical_path}")

    log_path = (
        temp_state_dir / "lumberjacks" / "test_lumberjack" / "logs" / "output.log"
    )
    rendered = Text.from_ansi(log_path.read_text(encoding="utf-8")).plain
    assert project_display_case.patch_label in rendered
    assert project_display_case.patch_key not in rendered
    assert canonical_path in rendered


def test_run_logs_canonical_routine_start_and_stop(
    temp_state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    axe_config: AxeConfig,
) -> None:
    config = LumberjackConfig(
        name="checks",
        description="Run checks",
        interval=60,
        chops=[],
    )
    lumberjack = Lumberjack("checks", config, axe_config)

    def _one_tick() -> None:
        lumberjack._running = False

    monkeypatch.setattr(lumberjack, "_run_tick", _one_tick)
    monkeypatch.setattr("sase.axe._lumberjack_core.os.chdir", lambda _path: None)
    monkeypatch.setattr(
        "sase.axe._lumberjack_core.init_telemetry",
        lambda *args, **kwargs: None,
    )

    assert lumberjack.run() is True

    log_path = temp_state_dir / "lumberjacks" / "checks" / "logs" / "output.log"
    rendered = Text.from_ansi(log_path.read_text(encoding="utf-8")).plain
    assert "Routine 'checks' started" in rendered
    assert "jobs: " in rendered
    assert "Routine 'checks' stopped" in rendered
    assert "Lumberjack 'checks' started" not in rendered
    assert "chops:" not in rendered


def test_tick_holds_job_starts_while_a_code_swap_is_live(
    temp_state_dir: Path,
    lumberjack_config: LumberjackConfig,
    axe_config: AxeConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lumberjack = Lumberjack("test_lumberjack", lumberjack_config, axe_config)
    lumberjack._swap_guard = lambda: True
    monkeypatch.setattr("sase.axe._lumberjack_core.code_swap_writer_live", lambda: True)
    monkeypatch.setattr(
        lumberjack,
        "_recover_pending_batches",
        lambda: pytest.fail("a held tick must not start any work"),
    )

    lumberjack._run_tick()
    lumberjack._run_tick()

    assert lumberjack._running is True
    assert lumberjack.restart_reason is None


def test_tick_after_a_completed_swap_stops_the_routine_for_a_restart(
    temp_state_dir: Path,
    lumberjack_config: LumberjackConfig,
    axe_config: AxeConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lumberjack = Lumberjack("test_lumberjack", lumberjack_config, axe_config)
    lumberjack._swap_guard = lambda: True
    monkeypatch.setattr(
        "sase.axe._lumberjack_core.code_swap_writer_live", lambda: False
    )
    monkeypatch.setattr(
        lumberjack,
        "_recover_pending_batches",
        lambda: pytest.fail("a stopping routine must not start any work"),
    )

    lumberjack._run_tick()

    assert lumberjack._running is False
    assert lumberjack.restart_reason is not None
    assert "code swap completed" in lumberjack.restart_reason


def test_real_swap_guard_stops_the_routine_after_a_real_swap(
    temp_state_dir: Path,
    lumberjack_config: LumberjackConfig,
    axe_config: AxeConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.core.code_swap_epoch import long_lived_swap_guard
    from sase.dev_update.code_swap_lock import code_swap_writer_lock

    monkeypatch.setenv("SASE_HOME", str(tmp_path / "swap-home"))
    monkeypatch.delenv("SASE_DISABLE_CODE_SWAP_LOCK", raising=False)
    lumberjack = Lumberjack("test_lumberjack", lumberjack_config, axe_config)
    lumberjack._swap_guard = long_lived_swap_guard()
    assert lumberjack._held_for_code_swap() is False

    with code_swap_writer_lock() as lock:
        assert lock.acquired
        assert lumberjack._held_for_code_swap() is True
        assert lumberjack.restart_reason is None

    assert lumberjack._held_for_code_swap() is True
    assert lumberjack.restart_reason is not None


# --- project-target drift ----------------------------------------------------

_RUN_CHOP = "sase.axe._lumberjack_chop.run_configured_chop_once"
_PROJECT_ROWS = "sase.axe._lumberjack_core.project_target_rows"


def _stub_success(**kwargs: Any) -> ChopRunOutcome:
    return ChopRunOutcome(
        lumberjack_name=kwargs["lumberjack_name"],
        chop_name=kwargs["chop"].name,
        status="success",
    )


def _project_row(name: str) -> dict[str, object]:
    return {
        "name": name,
        "project": name,
        "vcs": "gh",
        "workspace": f"gh:bobs-org/{name}",
        "workspace_dir": f"/workspaces/{name}",
        "enabled": True,
        "launchable": True,
    }


def _project_sourced_routine(
    rows: list[dict[str, object]], axe_config: AxeConfig
) -> Lumberjack:
    config = LumberjackConfig(
        name="external_mirror",
        description="Mirror external trackers",
        interval=900,
        chops=[
            ChopConfig(name=f"external_issue_mirror[{row['name']}]", description="")
            for row in rows
        ],
        project_targets_fingerprint=project_targets_fingerprint(rows),
    )
    return Lumberjack("external_mirror", config, axe_config)


def _routine_log(temp_state_dir: Path, name: str) -> str:
    """Return the routine's log text with console line wraps collapsed."""
    log_path = temp_state_dir / "lumberjacks" / name / "logs" / "output.log"
    plain = Text.from_ansi(log_path.read_text(encoding="utf-8")).plain
    return " ".join(plain.split())


def test_tick_restarts_the_routine_when_project_targets_drift(
    temp_state_dir: Path,
    axe_config: AxeConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lumberjack = _project_sourced_routine([_project_row("bob-sase")], axe_config)
    monkeypatch.setattr(_PROJECT_ROWS, lambda: [_project_row("sase-bob")])
    monkeypatch.setattr(
        lumberjack,
        "_recover_pending_batches",
        lambda: pytest.fail("a drifted routine must not start any work"),
    )

    with patch(_RUN_CHOP) as run_chop:
        lumberjack._run_tick()

    run_chop.assert_not_called()
    assert lumberjack._running is False
    assert lumberjack.restart_reason == (
        "Project targets changed (added: sase-bob; removed: bob-sase); "
        "restarting to re-expand jobs"
    )
    assert lumberjack.restart_reason in _routine_log(temp_state_dir, "external_mirror")
    # The skipped tick leaves the cadence alone, so the restart ticks at once.
    assert not (lumberjack_state_dir("external_mirror") / "cadence.json").exists()


def test_tick_runs_normally_when_project_targets_are_unchanged(
    temp_state_dir: Path,
    axe_config: AxeConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del temp_state_dir
    rows = [_project_row("sase"), _project_row("sase-core")]
    lumberjack = _project_sourced_routine(rows, axe_config)
    monkeypatch.setattr(_PROJECT_ROWS, lambda: list(reversed(rows)))

    with patch(_RUN_CHOP, side_effect=_stub_success) as run_chop:
        lumberjack._run_tick()

    assert run_chop.call_count == 2
    assert lumberjack._running is True
    assert lumberjack.restart_reason is None
    assert read_last_tick_at("external_mirror") is not None


def test_tick_keeps_its_expansion_when_project_rows_fail_to_load(
    temp_state_dir: Path,
    axe_config: AxeConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lumberjack = _project_sourced_routine([_project_row("sase")], axe_config)

    def _unreadable() -> list[dict[str, object]]:
        raise OSError("projects directory is unreadable")

    monkeypatch.setattr(_PROJECT_ROWS, _unreadable)

    with patch(_RUN_CHOP, side_effect=_stub_success) as run_chop:
        lumberjack._run_tick()

    assert run_chop.call_count == 1
    assert lumberjack._running is True
    assert lumberjack.restart_reason is None
    rendered = _routine_log(temp_state_dir, "external_mirror")
    assert "Could not re-check project targets" in rendered
    assert "projects directory is unreadable" in rendered


def test_routine_without_project_sourced_jobs_never_loads_project_rows(
    temp_state_dir: Path,
    lumberjack_config: LumberjackConfig,
    axe_config: AxeConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del temp_state_dir
    assert lumberjack_config.project_targets_fingerprint is None
    monkeypatch.setattr(
        _PROJECT_ROWS,
        lambda: pytest.fail("a routine without project jobs must not load rows"),
    )
    lumberjack = Lumberjack("test_lumberjack", lumberjack_config, axe_config)

    with patch(_RUN_CHOP, side_effect=_stub_success) as run_chop:
        lumberjack._run_tick()

    assert run_chop.call_count == 1
    assert lumberjack.restart_reason is None
