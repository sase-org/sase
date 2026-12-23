from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from sase.config import core as config_core
from sase.config.core import clear_config_cache
from sase.config.tools import get_tool_runs_config
from tests import _suite_gate_budget as budget_module
from tests._suite_gate_budget import (
    _calculate_default_token_budget,
    _read_mem_available_kib,
    automatic_worker_range,
    configured_token_budget,
)


pytestmark = pytest.mark.contract

_GIB_KIB = 1024 * 1024


@pytest.mark.parametrize(
    ("cpu_count", "mem_available_gib", "expected"),
    [
        (64, 64, 32),
        (8, 64, 7),
        (64, 10, 2),
        (2, 64, 1),
        (None, 64, 1),
        (64, None, 4),
        # A 4-vCPU CI runner must get real parallelism; a flat CPU reserve used to
        # collapse this shape to a single worker and serialize the whole CI matrix.
        (4, 14, 3),
    ],
)
def test_default_budget_arithmetic(
    cpu_count: int | None, mem_available_gib: int | None, expected: int
) -> None:
    mem_available_kib = (
        None if mem_available_gib is None else mem_available_gib * _GIB_KIB
    )

    assert (
        _calculate_default_token_budget(
            cpu_count=cpu_count, mem_available_kib=mem_available_kib
        )
        == expected
    )


@pytest.mark.parametrize(
    "contents",
    [
        "MemTotal: 123 kB\n",
        "MemAvailable:\n",
        "MemAvailable: nope kB\n",
        "MemAvailable: 100 MB\n",
        "MemAvailable: -1 kB\n",
    ],
)
def test_meminfo_missing_or_malformed_is_unavailable(
    tmp_path: Path, contents: str
) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(contents, encoding="utf-8")

    assert _read_mem_available_kib(meminfo) is None


def test_meminfo_reads_available_kib(tmp_path: Path) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal: 999 kB\nMemAvailable: 123456 kB\n", encoding="utf-8")

    assert _read_mem_available_kib(meminfo) == 123456


def test_explicit_budget_override_and_invalid_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_TEST_GATE_SLOTS", "7")

    assert configured_token_budget() == (7, True)

    for invalid in ("", "0", "-1", "many"):
        monkeypatch.setenv("SASE_TEST_GATE_SLOTS", invalid)
        with pytest.raises(pytest.UsageError, match="SASE_TEST_GATE_SLOTS"):
            configured_token_budget()


def _use_host(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    mem_available_gib: int = 64,
    config: str | None = None,
) -> None:
    """Pretend to be a 64-core host with this memory and user config text."""
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(
        f"MemAvailable: {mem_available_gib * _GIB_KIB} kB\n", encoding="utf-8"
    )
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    if config is not None:
        (config_dir / "sase.yml").write_text(config, encoding="utf-8")
    monkeypatch.delenv("SASE_TEST_GATE_SLOTS", raising=False)
    monkeypatch.setattr(budget_module, "_MEMINFO_PATH", meminfo)
    monkeypatch.setattr(budget_module.os, "cpu_count", lambda: 64)
    monkeypatch.setattr(config_core, "CONFIG_DIR", config_dir)
    clear_config_cache()


def _max_workers(value: object) -> str:
    return yaml.safe_dump({"tool_runs": {"max_test_workers": value}})


@pytest.mark.parametrize(
    ("mem_available_gib", "config", "expected"),
    [
        (64, None, 32),
        (64, _max_workers(None), 32),
        (64, _max_workers(16), 16),
        # Memory sizing still wins below the configured maximum.
        (10, _max_workers(16), 2),
        # The setting only lowers the maximum.
        (64, _max_workers(64), 32),
    ],
)
def test_host_maximum_bounds_the_computed_budget(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    mem_available_gib: int,
    config: str | None,
    expected: int,
) -> None:
    _use_host(monkeypatch, tmp_path, mem_available_gib=mem_available_gib, config=config)

    assert configured_token_budget() == (expected, False)


def test_explicit_slots_win_over_the_host_maximum(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _use_host(monkeypatch, tmp_path, config=_max_workers(16))
    monkeypatch.setenv("SASE_TEST_GATE_SLOTS", "24")

    assert configured_token_budget() == (24, True)


@pytest.mark.parametrize(
    "config",
    [
        _max_workers(0),
        _max_workers(-1),
        _max_workers(1.5),
        _max_workers(True),
        _max_workers("16"),
        "tool_runs: 16\n",
        "tool_runs: [unclosed\n",
    ],
)
def test_invalid_config_keeps_the_default_maximum(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, config: str
) -> None:
    _use_host(monkeypatch, tmp_path, config=config)

    assert configured_token_budget() == (32, False)


def test_config_loader_failure_keeps_the_default_maximum(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _use_host(monkeypatch, tmp_path, config=_max_workers(16))

    def fail(_local_path: Path | None) -> dict[str, object]:
        raise OSError("unreadable")

    monkeypatch.setattr(config_core, "load_merged_config_for_local_path", fail)

    assert configured_token_budget() == (32, False)


def test_project_config_does_not_resize_the_host_pool(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _use_host(monkeypatch, tmp_path)
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    (project / "sase").mkdir()
    (project / "sase" / "sase.yml").write_text(_max_workers(2), encoding="utf-8")
    monkeypatch.chdir(project)
    clear_config_cache()

    assert configured_token_budget() == (32, False)


def test_retention_policy_accepts_the_host_maximum(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _use_host(monkeypatch, tmp_path, config=_max_workers(16))

    assert get_tool_runs_config()["summary_days"] >= 1


def test_automatic_range_clamps_defaults_and_validates_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("SASE_PYTEST_WORKER_FLOOR", raising=False)
    monkeypatch.delenv("SASE_PYTEST_WORKER_CEILING", raising=False)
    assert automatic_worker_range(2) == (2, 2)
    assert automatic_worker_range(28) == (4, 14)
    assert automatic_worker_range(32) == (4, 14)

    monkeypatch.setenv("SASE_PYTEST_WORKER_FLOOR", "3")
    monkeypatch.setenv("SASE_PYTEST_WORKER_CEILING", "2")
    with pytest.raises(pytest.UsageError, match="FLOOR.*CEILING"):
        automatic_worker_range(8)

    monkeypatch.setenv("SASE_PYTEST_WORKER_FLOOR", "9")
    monkeypatch.setenv("SASE_PYTEST_WORKER_CEILING", "9")
    with pytest.raises(pytest.UsageError, match="FLOOR=9.*8-token"):
        automatic_worker_range(8)
