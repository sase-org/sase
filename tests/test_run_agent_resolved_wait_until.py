"""An absolute ``%wait`` time keeps its date however often it is read."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from sase.axe import _run_agent_runner_admission, run_agent_runner
from sase.axe.run_agent_runner_state import RunnerRunState
from sase.axe.run_agent_wait_progress import resolved_wait_until
from sase.core.time import local_now
from sase.llm_provider.preprocessing import preprocess_prompt_early
from sase.macro._directive_time import scoped_resolved_wait_until
from sase.macro.directives import DirectiveError, parse_absolute_time

PAST = "2026-01-05T14:30:00"


@pytest.mark.parametrize("token", ["1430", "260105/1430"])
def test_a_resolved_time_keeps_its_date(token: str) -> None:
    with scoped_resolved_wait_until(PAST):
        assert parse_absolute_time(token) == PAST


def test_other_times_are_read_as_ever() -> None:
    with scoped_resolved_wait_until(PAST):
        later = parse_absolute_time("1431")
        assert later is not None and later > local_now().isoformat()
        with pytest.raises(DirectiveError, match="in the past"):
            parse_absolute_time("260105/1431")
    with pytest.raises(DirectiveError, match="in the past"):
        parse_absolute_time("260105/1430")
    assert parse_absolute_time("1430") != PAST


@pytest.mark.parametrize("value", [None, "", "soon", "2026-01-05T14:30:00+00:00"])
def test_only_an_authored_time_is_kept(value: str | None) -> None:
    with scoped_resolved_wait_until(value):
        assert parse_absolute_time("1430") != PAST


@pytest.mark.parametrize(
    ("meta", "waiting", "expected"),
    [
        ({"wait_until": PAST}, None, PAST),
        # A bootstrap that starts a new record leaves only the marker.
        ({}, {"wait_until": PAST}, PAST),
        ({"wait_duration": 60}, {"wait_duration": 60, "wait_until": PAST}, None),
        ({}, None, None),
        ({"wait_until": 5}, None, None),
    ],
)
def test_the_resolved_time_comes_from_the_turns_records(
    tmp_path: Path,
    meta: dict[str, object],
    waiting: dict[str, object] | None,
    expected: str | None,
) -> None:
    (tmp_path / "agent_meta.json").write_text(json.dumps(meta))
    if waiting is not None:
        (tmp_path / "waiting.json").write_text(json.dumps(waiting))
    assert resolved_wait_until(str(tmp_path)) == expected


def _state(artifacts_dir: Path) -> RunnerRunState:
    return RunnerRunState(
        cl_name="work",
        project_file=str(artifacts_dir / "project.sase"),
        prompt_file=str(artifacts_dir / "prompt.md"),
        output_path=str(artifacts_dir / "output.log"),
        workflow_name="ace(run)-20260105120000",
        timestamp="20260105120000",
        update_target="",
        is_home_mode=False,
        workspace_dir=str(artifacts_dir / "workspace"),
        workspace_num=7,
        project_name="proj",
        artifacts_timestamp="20260105120000",
        artifacts_dir=str(artifacts_dir),
    )


@pytest.mark.parametrize("first_boot", [True, False])
def test_the_runner_reads_a_time_that_has_passed(
    tmp_path: Path, first_boot: bool
) -> None:
    """At bootstrap only a turn that had resolved it may; at launch every one."""
    target = local_now().replace(second=0, microsecond=0) - timedelta(minutes=2)
    prompt = f"%wait(time={target:%y%m%d/%H%M})\nDo work"
    if not first_boot:
        (tmp_path / "agent_meta.json").write_text(
            json.dumps({"wait_until": target.isoformat()})
        )
    read: list[str | None] = []

    def bootstrap(_state: RunnerRunState) -> SimpleNamespace:
        wait_until = target.isoformat()
        if not first_boot:
            wait_until = preprocess_prompt_early(prompt).directives.wait_until
        return SimpleNamespace(info=SimpleNamespace(wait_until=wait_until))

    def launch(_state: RunnerRunState, _bootstrap: object, **_kwargs: object) -> None:
        read.append(preprocess_prompt_early(prompt).directives.wait_until)

    with (
        patch.object(run_agent_runner, "bootstrap_agent_run", side_effect=bootstrap),
        patch.object(run_agent_runner, "admit_bootstrapped_agent", side_effect=launch),
    ):
        run_agent_runner._run_agent(_state(tmp_path))

    assert read == [target.isoformat()]


@pytest.mark.parametrize("waits_on_disk", [True, False])
def test_the_runner_takes_up_a_wait_that_its_prompt_has_lost(
    tmp_path: Path, waits_on_disk: bool
) -> None:
    if waits_on_disk:
        (tmp_path / "waiting.json").write_text(
            json.dumps({"timestamp": "20260105120000", "waiting_for": ["dep"]})
        )
    info = SimpleNamespace(
        wait_names=[],
        wait_identity_deps=[],
        wait_fork_sources=[],
        wait_beads=[],
        wait_hoods=[],
        wait_duration=None,
        wait_until=None,
        local_macros={},
    )
    bootstrap = SimpleNamespace(info=info, agent_meta={}, has_dependency_wait=False)

    with patch.object(
        _run_agent_runner_admission, "wait_for_dependencies", return_value=True
    ) as wait:
        blocked = _run_agent_runner_admission._wait_for_dependencies_phase(
            _state(tmp_path),
            bootstrap,  # type: ignore[arg-type]
        )

    assert blocked is waits_on_disk
    assert wait.call_count == int(waits_on_disk)
