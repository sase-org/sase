"""Verdict-merge tests for the exercise_release tool."""

from __future__ import annotations

import json
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from tests._exercise_release_tool_helpers import CORE_VERSION
from tests._exercise_release_tool_helpers import load_tool


pytestmark = pytest.mark.contract


@pytest.fixture(scope="module")
def tool() -> ModuleType:
    return load_tool()


def _pass_leg(os_name: str, artifact: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "os": os_name,
        "artifact": artifact,
        "candidate_id": "candidate-abc",
        "generation": 1,
        "run_id": 1,
        "attempt": 1,
        "core_version": CORE_VERSION,
        "verdict": "pass",
        "failing_step": None,
        "reason": None,
        "steps": [],
    }


def _write_legs(tmp_path: Path, legs: dict[str, dict[str, Any]]) -> list[Path]:
    paths = []
    for name, leg in legs.items():
        path = tmp_path / name
        path.write_text(json.dumps(leg), encoding="utf-8")
        paths.append(path)
    return paths


def test_merge_all_green(tool: ModuleType, tmp_path: Path) -> None:
    legs = {
        f"exercise-{os_name}-{artifact}.json": _pass_leg(os_name, artifact)
        for os_name, artifact in tool.EXPECTED_LEGS
    }
    merged = tool.merge_legs(
        _write_legs(tmp_path, legs),
        candidate_id="candidate-abc",
        generation=1,
        run_id=1,
        attempt=1,
    )
    assert merged["verdict"] == "pass"
    assert merged["reason"] == "4/4 legs green for candidate-abc"


def test_merge_probe_case_reports_exercise_red_macos(
    tool: ModuleType, tmp_path: Path
) -> None:
    legs = {
        f"exercise-{os_name}-{artifact}.json": _pass_leg(os_name, artifact)
        for os_name, artifact in tool.EXPECTED_LEGS
    }
    for artifact in ("wheel", "sdist"):
        name = f"exercise-macos-latest-{artifact}.json"
        legs[name] = {
            **legs[name],
            "verdict": "fail",
            "failing_step": "core-pin",
            "reason": "installed core missing",
        }
    merged = tool.merge_legs(
        _write_legs(tmp_path, legs),
        candidate_id="candidate-abc",
        generation=1,
        run_id=1,
        attempt=1,
    )
    assert merged["verdict"] == "fail"
    assert merged["reason"].startswith("EXERCISE_RED(macos)")


def test_merge_missing_leg_is_red(tool: ModuleType, tmp_path: Path) -> None:
    legs = {
        f"exercise-{os_name}-{artifact}.json": _pass_leg(os_name, artifact)
        for os_name, artifact in tool.EXPECTED_LEGS
        if (os_name, artifact) != ("macos-latest", "sdist")
    }
    merged = tool.merge_legs(
        _write_legs(tmp_path, legs),
        candidate_id="candidate-abc",
        generation=1,
        run_id=1,
        attempt=1,
    )
    assert merged["verdict"] == "fail"
    assert merged["reason"].startswith("EXERCISE_RED(macos)")
    assert "macos-sdist evidence missing" in merged["reason"]


def test_merge_linux_failure_names_linux(tool: ModuleType, tmp_path: Path) -> None:
    legs = {
        f"exercise-{os_name}-{artifact}.json": _pass_leg(os_name, artifact)
        for os_name, artifact in tool.EXPECTED_LEGS
    }
    name = "exercise-ubuntu-latest-wheel.json"
    legs[name] = {
        **legs[name],
        "verdict": "fail",
        "failing_step": "health",
        "reason": "core probe red",
    }
    merged = tool.merge_legs(
        _write_legs(tmp_path, legs),
        candidate_id="candidate-abc",
        generation=1,
        run_id=1,
        attempt=1,
    )
    assert merged["verdict"] == "fail"
    assert merged["reason"].startswith("EXERCISE_RED(linux)")


def test_merge_unreadable_leg_is_red(tool: ModuleType, tmp_path: Path) -> None:
    legs = {
        f"exercise-{os_name}-{artifact}.json": _pass_leg(os_name, artifact)
        for os_name, artifact in tool.EXPECTED_LEGS
    }
    bad = tmp_path / "exercise-ubuntu-latest-wheel.json"
    bad.write_text("{not json", encoding="utf-8")
    paths = [bad] + [
        tmp_path / name for name in legs if name != "exercise-ubuntu-latest-wheel.json"
    ]
    for name, leg in legs.items():
        if name != "exercise-ubuntu-latest-wheel.json":
            (tmp_path / name).write_text(json.dumps(leg), encoding="utf-8")
    merged = tool.merge_legs(
        paths, candidate_id="candidate-abc", generation=1, run_id=1, attempt=1
    )
    assert merged["verdict"] == "fail"
    assert merged["reason"].startswith("EXERCISE_RED(linux)")
