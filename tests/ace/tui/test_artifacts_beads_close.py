"""Closing a bead from the TUI, down to the agents a cancel stops."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from sase.ace.tui.actions._artifacts_beads_mutations import (
    ArtifactsBeadsMutationActionsMixin,
)
from sase.ace.tui.actions.proc_actions import TrackedProcResult
from sase.ace.tui.modals.bead_close_modal import BeadCloseResult
from sase.agent.bead_stop import BeadAgent, BeadAgentsReport
from sase.bead.model import Issue, IssueType
from tests.test_bead.bead_changes_test_helpers import (
    BeadChangesWorld,
    make_bead_changes_world,
)


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> BeadChangesWorld:
    made = make_bead_changes_world(tmp_path, monkeypatch, capsys)
    made.as_person()
    return made


class _Host(ArtifactsBeadsMutationActionsMixin):
    """The part of the app a close uses, with workers that run at once."""

    def __init__(self) -> None:
        self.notify = Mock()
        self.workers: list[str] = []

    def _submit_session_worker(
        self,
        proc_type: str,
        body: Callable[[], TrackedProcResult[Any]],
        *,
        on_complete: Callable[[Any], None],
        **_kwargs: Any,
    ) -> None:
        self.workers.append(proc_type)
        on_complete(body())


@pytest.fixture(name="stops")
def recorded_stops(
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, tuple[str, ...], Path]]:
    stops = []

    def stop(
        project: str, bead_ids: tuple[str, ...], *, beads_dir: Path, deadline: float
    ) -> BeadAgentsReport:
        del deadline
        stops.append((project, tuple(bead_ids), beads_dir))
        agent = BeadAgent("/turns/a", "a", project, "ended", "stopped")
        return BeadAgentsReport(
            project, tuple(bead_ids), agents=(agent,), newly_stopped=(agent.key,)
        )

    monkeypatch.setattr("sase.agent.bead_stop.stop_bead_agents", stop)
    monkeypatch.setattr(
        "sase.ace.tui.actions._stranded_resolve_actions"
        ".schedule_stranded_resolve_refresh",
        Mock(),
    )
    return stops


def _close(world: BeadChangesWorld, resolution: str, *, keep: bool = False) -> _Host:
    host = _Host()
    host._submit_bead_close(
        Issue(world.bead_id, "Worked bead", issue_type=IssueType.PLAN),
        "alpha",
        world.person_store,
        BeadCloseResult(resolution, "Not needed", None, False, keep_agents=keep),
    )
    return host


def test_a_cancel_stops_the_agents_after_it_is_saved(
    world: BeadChangesWorld, stops: list[tuple[str, tuple[str, ...], Path]]
) -> None:
    host = _close(world, "canceled")

    assert host.workers == ["bead-close", "bead-stop-agents"]
    assert stops == [("alpha", (world.bead_id,), world.person_store)]
    host.notify.assert_called_once_with(
        "Stopped a.",
        title=f"Canceled {world.bead_id}",
        severity="information",
        markup=False,
    )


@pytest.mark.parametrize(
    ("resolution", "keep"), [("done", False), ("superseded", False), ("canceled", True)]
)
def test_any_other_close_stops_nobody(
    world: BeadChangesWorld,
    stops: list[tuple[str, tuple[str, ...], Path]],
    resolution: str,
    keep: bool,
) -> None:
    host = _close(world, resolution, keep=keep)

    assert host.workers == ["bead-close"] and stops == []
    last = world.events(world.person_store)[-1]
    assert ("keep_agents" in str(last)) is keep
