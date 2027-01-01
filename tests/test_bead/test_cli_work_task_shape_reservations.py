"""A swarm rerun reserves real names, and every member keeps the declared tribe."""

from __future__ import annotations

from collections.abc import Callable
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.agent.clan_membership import (
    AGENT_CLAN_FIELD,
    AGENT_CLAN_GENERATION_FIELD,
    AGENT_CLAN_TRIBE_FIELD,
    CLAN_MEMBERSHIP_ENV,
    CLAN_TRIBE_HANDOFF_ENV,
)
from sase.agent.names import lookup_registered_name
from sase.bead.cli_work_launch import launch_bead_work_agents
from tests._multi_prompt_launcher_launch_helpers import spawn_result_with_planned_name
from tests.agent._launch_guard_helpers import install_disables
from tests.test_bead._task_shape_helpers import (
    ROLES,
    SWARM_BLOCK,
    ShapeCli,
    shape_cli_fixture,  # noqa: F401 (registers the shape_cli fixture)
)
from tests.test_bead._work_sase_swarm_helpers import (
    install_swarm_fixture,  # noqa: F401 (registers the install_swarm fixture)
    swarm_cli_fixture,  # noqa: F401 (registers the swarm_cli fixture)
)
from tests.test_parallel_agent_session_metadata import _extract_runner_metadata


@pytest.fixture
def spawned(
    shape_cli: Callable[[str], ShapeCli], monkeypatch: pytest.MonkeyPatch
) -> tuple[ShapeCli, dict[str, dict[str, Any]]]:
    """Launch for real up to the process start, and record each start by name."""
    cli = shape_cli(SWARM_BLOCK)
    starts: dict[str, dict[str, Any]] = {}

    def _spawn(**kwargs: Any) -> Any:
        starts[kwargs["extra_env"]["SASE_AGENT_PLANNED_NAME"]] = kwargs
        return spawn_result_with_planned_name(**kwargs)

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        launch_bead_work_agents,
    )
    monkeypatch.setattr("sase.agent.launcher.spawn_agent_subprocess", _spawn)
    monkeypatch.setattr(
        "sase.running_field.claim_next_axe_workspace", MagicMock(return_value=100)
    )
    monkeypatch.setattr(
        "sase.running_field.get_workspace_directory_for_num",
        MagicMock(return_value=("/ws/100", None)),
    )
    install_disables(monkeypatch, {})
    return cli, starts


def _runner_meta(cli: ShapeCli, start: dict[str, Any], timestamp: str) -> Any:
    """Boot one captured start far enough to write its metadata."""
    env = {
        key: start["extra_env"][key]
        for key in (CLAN_MEMBERSHIP_ENV, CLAN_TRIBE_HANDOFF_ENV)
        if key in start["extra_env"]
    }
    return _extract_runner_metadata(
        start["prompt"],
        artifacts_dir=cli.home / ".sase/projects/sase/artifacts/ace-run" / timestamp,
        env=env,
    ).meta


def test_a_full_launch_records_the_declared_tribe_on_every_member(
    spawned: tuple[ShapeCli, dict[str, dict[str, Any]]],
) -> None:
    cli, starts = spawned
    assert cli.launch().launched

    assert set(starts) == {f"{cli.task_id}.{role}" for role in ROLES}
    for index, (name, start) in enumerate(starts.items()):
        meta = _runner_meta(cli, start, f"2026050112000{index}")
        assert meta["name"] == name
        assert meta[AGENT_CLAN_FIELD] == cli.task_id
        assert meta[AGENT_CLAN_TRIBE_FIELD] == "research"
        # Only the member that declares the clan sets its effective tribe.
        assert ("clan_tribe" in meta) is name.endswith(".final")


@pytest.mark.parametrize("running", ["alpha", "final"])
def test_a_partial_rerun_joins_the_generation_that_still_runs(
    spawned: tuple[ShapeCli, dict[str, dict[str, Any]]], running: str
) -> None:
    cli, starts = spawned
    task = cli.task_id
    cli.swarm(task, live={running: "live"})
    cli.assign(f"{task}.final")

    assert cli.launch().launched

    assert set(starts) == {f"{task}.{role}" for role in ROLES if role != running}
    clan = lookup_registered_name(task)
    assert clan is not None and clan["clan_generation"] == f"g-{task}"
    for index, start in enumerate(starts.values()):
        payload = json.loads(start["extra_env"][CLAN_MEMBERSHIP_ENV])
        assert (payload["clan_name"], payload["generation"]) == (task, f"g-{task}")
        meta = _runner_meta(cli, start, f"2026050112000{index}")
        assert meta[AGENT_CLAN_GENERATION_FIELD] == f"g-{task}"
        assert meta[AGENT_CLAN_TRIBE_FIELD] == "research"
        assert "clan_tribe" not in meta
