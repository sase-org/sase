"""Shared loader and builders for the release-metrics tests."""

from __future__ import annotations

import importlib.util
import sys
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "tools" / "_release_metrics.py"
TOOLS_DIR = str(ROOT / "tools")

# Once per process, not per test: re-inserting on every test grows sys.path,
# which the global-leak gate reports as poisoning.
if TOOLS_DIR not in sys.path:
    sys.path.insert(0, TOOLS_DIR)


@pytest.fixture(name="metrics")
def metrics_fixture() -> ModuleType:
    loader = SourceFileLoader("release_metrics_test_module", str(SCRIPT))
    spec = importlib.util.spec_from_file_location(
        "release_metrics_test_module", SCRIPT, loader=loader
    )
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def inventory() -> dict[str, object]:
    return {
        "checks": [
            {"id": "lint", "workflow": "ci.yml", "job_name": "lint"},
            {
                "id": "test-3.12",
                "workflow": "ci.yml",
                "job_name": "test (3.12)",
            },
            {
                "id": "exercise",
                "workflow": "release.yml",
                "job_name": "exercise",
                "required_legs": list(range(4)),
            },
        ]
    }
