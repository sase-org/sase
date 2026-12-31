"""The jobs of a tick never import the standing modules at the same time."""

from __future__ import annotations

import ast
import importlib.util
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

import sase.axe
from sase.axe import standing_preload
from sase.axe.config import AxeConfig, ChopConfig, LumberjackConfig
from sase.axe.lumberjack import Lumberjack
from sase.axe.standing_preload import (
    STANDING_PRELOAD_MODULES,
    preload_standing_modules,
)

pytest_plugins = ("tests._axe_lumberjack_fixtures",)

_THREADED_IMPORTS = """
import importlib, sys, threading
import sase.axe.lumberjack
from sase.axe.standing_preload import STANDING_PRELOAD_MODULES as names
from sase.axe.standing_preload import preload_standing_modules

assert "sase.axe.standing_settle" not in sys.modules
preload_standing_modules()
missing = [name for name in names if name not in sys.modules]
assert not missing, missing
barrier = threading.Barrier(len(names))
errors = []

def load(name):
    barrier.wait()
    try:
        importlib.import_module(name)
    except BaseException as exc:
        errors.append(f"{name}: {exc!r}")

threads = [threading.Thread(target=load, args=(name,)) for name in names]
for thread in threads:
    thread.start()
for thread in threads:
    thread.join()
assert not errors, errors
"""


def test_threads_can_import_everything_after_the_preload() -> None:
    result = subprocess.run(
        [sys.executable, "-c", _THREADED_IMPORTS],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr


def _function_imports(path: Path) -> Iterator[str]:
    """Yield every ``sase`` module that a function in *path* imports."""
    for function in ast.walk(ast.parse(path.read_text())):
        if not isinstance(function, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        for node in ast.walk(function):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = importlib.util.resolve_name(
                    "." * node.level + (node.module or ""), "sase.axe"
                )
                # ``from package import module`` loads the module, too.
                parts = [f"{base}.{alias.name}" for alias in node.names]
                is_package = bool(
                    (spec := importlib.util.find_spec(base))
                    and spec.submodule_search_locations
                )
                modules = [
                    part
                    for part in parts
                    if is_package and importlib.util.find_spec(part)
                ]
                names = modules or [base]
            else:
                continue
            yield from (name for name in names if name.split(".")[0] == "sase")


def test_the_preload_names_every_import_inside_a_standing_function() -> None:
    [package] = sase.axe.__path__
    paths = sorted(Path(package).glob("standing_*.py"))
    found = {name for path in paths for name in _function_imports(path)}
    assert "sase.agent.bead_stop.report" in found
    assert found - set(STANDING_PRELOAD_MODULES) == set()


def test_a_module_that_cannot_be_imported_is_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        standing_preload,
        "STANDING_PRELOAD_MODULES",
        ("sase.axe.no_such_module", "sase.axe.standing_store"),
    )
    monkeypatch.delitem(sys.modules, "sase.axe.standing_store", raising=False)
    preload_standing_modules()
    assert "sase.axe.standing_store" in sys.modules


def test_a_tick_preloads_before_it_submits_a_job(
    temp_state_dir: Path,
    axe_config: AxeConfig,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    del temp_state_dir
    calls: list[str] = []
    monkeypatch.setattr(
        standing_preload, "preload_standing_modules", lambda: calls.append("preload")
    )

    class Executor(_RecordingExecutor):
        log = calls

    monkeypatch.setattr("sase.axe._lumberjack_tick.ThreadPoolExecutor", Executor)
    monkeypatch.setattr("sase.axe._lumberjack_tick.as_completed", lambda _futures: ())
    monkeypatch.setattr("sase.axe.check_cycles.find_all_patches", lambda *_a, **_k: [])
    routine = LumberjackConfig(
        name="daily",
        description="Checks",
        interval=5,
        chops=[ChopConfig(name="docs", description="")],
    )
    Lumberjack("daily", routine, axe_config)._run_tick()
    assert calls == ["preload", "submit"]


class _RecordingExecutor:
    log: list[str]

    def __init__(self, **_options: object) -> None:
        pass

    def __enter__(self) -> _RecordingExecutor:
        return self

    def __exit__(self, *_exc: object) -> None:
        pass

    def submit(self, *_args: object) -> object:
        self.log.append("submit")
        return object()
