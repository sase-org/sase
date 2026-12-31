"""Standing settings of a job: its config, its script's result, and the doctor."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.axe import config, state
from sase.axe._config_types import StandingRunsConfig
from sase.axe.config import AxeConfig, ChopConfig, LumberjackConfig
from sase.chops import ChopResultBuilder
from sase.config.inventory import load_config_schema
from sase.core.axe_chop_facade import validate_chop_result
from sase.feature_flags import override_flags
from tests._axe_chop_doctor_helpers import report_for_config

pytest_plugins = ["tests.axe_chop_runner_fixtures"]


def _jobs(job: dict[str, object]) -> list[ChopConfig]:
    routine = {"description": "Checks", "chops": {"files": job}}
    return config._parse_lumberjacks({"daily": routine})["daily"].chops


def test_a_target_can_override_the_key_and_one_limit() -> None:
    job = {
        "description": "Check files",
        "standing": "file-size",
        "runs": {"per_day": 5, "observe": True},
        "for_each": [
            {"project": "one"},
            {
                "project": "two",
                "overrides": {"standing": "size", "runs": {"observe": False}},
            },
        ],
    }
    assert [(chop.standing, chop.runs) for chop in _jobs(job)] == [
        ("file-size", StandingRunsConfig(per_day=5, observe=True)),
        ("size", StandingRunsConfig(per_day=5)),
    ]


def test_a_job_that_says_nothing_has_no_standing_task() -> None:
    [chop] = _jobs({"description": "Check files"})
    assert (chop.standing, chop.runs) == (
        None,
        StandingRunsConfig(per_day=12, review="misses", observe=False),
    )


def test_the_schema_describes_both_job_forms() -> None:
    text = str(load_config_schema())
    assert text.count("'per_day'") == 2
    assert text.count("Key of the standing task this job works for") == 2


def test_a_result_reports_what_is_false_and_what_a_launch_works_on() -> None:
    builder = ChopResultBuilder(summary="checked")
    assert "findings" not in builder.to_dict()
    builder.add_finding("a.py", "900 lines", title="Split a.py")
    builder.add_finding("b.py", "800 lines")
    builder.propose("Split it", "git:sase", item="a.py")
    result = validate_chop_result(builder.to_dict())
    assert result["findings"] == [
        {"item": "a.py", "evidence": "900 lines", "title": "Split a.py"},
        {"item": "b.py", "evidence": "800 lines"},
    ]
    assert result["proposed_launches"][0]["item"] == "a.py"
    assert ChopResultBuilder(findings=[]).to_dict()["findings"] == []


@pytest.mark.parametrize(
    ("standing", "source", "status", "launched", "proposed", "warns"),
    [
        (None, "scheduled", "action_succeeded", True, False, True),
        (None, "scheduled", "action_failed", False, True, True),
        ("file-size", "scheduled", "action_succeeded", True, False, False),
        (None, "manual", "action_succeeded", True, False, False),
        (None, "oneshot", "action_succeeded", True, False, False),
        (None, "scheduled", "success", False, False, False),
    ],
)
@pytest.mark.parametrize("flag_on", [True, False])
def test_the_doctor_warns_about_launches_without_a_standing_task(
    temp_state_dir: Path,
    standing: str | None,
    source: state.ChopRunSource,
    status: state.ChopRunStatus,
    launched: bool,
    proposed: bool,
    warns: bool,
    flag_on: bool,
) -> None:
    del temp_state_dir
    state.write_chop_run(
        state.ChopRunEntry(
            run_id="run1",
            lumberjack_name="daily",
            chop_name="files",
            started_at="2026-12-28T12:00:00Z",
            finished_at="2026-12-28T12:00:01Z",
            duration_ms=1,
            status=status,
            source=source,
            launches=[{"agent_name": "split"}] if launched else [],
            proposals=[{"agent_name": "split"}] if proposed else [],
        )
    )
    chop = ChopConfig(name="files", description="Check files", standing=standing)
    with override_flags(scheduled_agents_require_standing_task=flag_on):
        report = report_for_config(
            AxeConfig(
                lumberjacks={
                    "daily": LumberjackConfig(
                        name="daily", description="Checks", interval=60, chops=[chop]
                    )
                }
            )
        )
    found = [check for check in report.checks if check.id == "standing_tasks"]
    assert [(check.status, check.details) for check in found] == (
        [("WARN", ("daily/files",))] if warns else []
    )
    for check in found:
        steps = " ".join(check.next_steps)
        assert "standing: <key>" in steps and "sase standing new" in steps
        if flag_on:
            assert "refused" in check.summary
            assert "later version" not in steps
        else:
            assert "later version" in steps
