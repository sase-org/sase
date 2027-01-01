"""``sase bead work <tale>`` starts nothing when the task is taken or changed."""

from __future__ import annotations

from typing import Any

import pytest

from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    live_process,  # noqa: F401 (registers the process fixture)
)
from tests._plan_coder_helpers import (
    coder_world,  # noqa: F401 (registers the coders fixture)
    takeover_world,  # noqa: F401 (registers the world fixture)
)
from tests._tale_work_helpers import (
    TaleWorld,
    tale_world,  # noqa: F401 (registers the tales fixture)
)


def test_a_running_coder_is_reported_and_not_doubled(
    tales: TaleWorld, process: LiveProcess
) -> None:
    bead, ref = tales.approved_tale("old")
    tales.coders.beads.turn(bead, name="old", **RUNNING, **process())
    tales.coders.index()
    before = tales.state()

    ran = tales.run(ref, "-y")
    shown = tales.run(ref, "-j").json

    assert (ran.code, ran.prompts) == (0, []), ran.text
    assert f"Task {bead} is already running as old" in ran.out
    assert (shown["launch_state"], shown["agent_name"]) == ("already_running", "old")
    assert shown["launched"] is False
    assert tales.state() == before


def test_an_agent_under_another_name_is_found_by_its_bead(
    tales: TaleWorld, process: LiveProcess
) -> None:
    """The bead still names a dead worker, and its next agent has not started yet."""
    bead, ref = tales.approved_tale("dead")
    tales.coders.beads.ended_turn("dead")
    tales.coders.beads.turn(bead, name="queued", **process())
    tales.coders.index()

    ran = tales.run(ref, "-y")

    assert (ran.code, ran.prompts) == (0, []), ran.text
    assert f"Task {bead} is already running as queued" in ran.out


def test_a_stale_registry_hides_no_agent_and_is_not_repaired_by_a_preview(
    tales: TaleWorld, process: LiveProcess
) -> None:
    from sase.agent.names._registry_store import registry_path

    bead, ref = tales.approved_tale("old")
    tales.coders.beads.turn(bead, name="old", **RUNNING, **process())
    from tests._bead_stop_helpers import index_turns

    index_turns()
    registry = registry_path()
    before = registry.read_bytes() if registry.exists() else None

    ran = tales.run(ref, "-n")

    assert "is already running as old" in ran.out
    assert (registry.read_bytes() if registry.exists() else None) == before


def _while_confirming(monkeypatch: pytest.MonkeyPatch, happens: Any) -> None:
    def confirm(_question: str) -> bool:
        happens()
        return True

    monkeypatch.setattr("sase.bead.cli_work_plan._confirm", confirm)


def test_a_worker_that_appears_while_confirming_wins(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch, process: LiveProcess
) -> None:
    bead, ref = tales.approved_tale()

    def starts() -> None:
        tales.coders.beads.turn(bead, name="fast", **RUNNING, **process())
        tales.coders.index()

    _while_confirming(monkeypatch, starts)

    ran = tales.run(ref)

    assert (ran.code, ran.prompts) == (0, []), ran.text
    assert "is already running as fast" in ran.out


@pytest.mark.parametrize("approved", [True, False])
def test_a_cancel_while_confirming_stops_the_launch(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch, approved: bool
) -> None:
    bead = tales.task()
    proposal = tales.proposal(bead)
    if approved:
        tales.approve(proposal)
    _while_confirming(monkeypatch, lambda: tales.coders.beads.cancel(bead))

    ran = tales.run(str(proposal))

    assert (ran.code, ran.prompts) == (1, [])
    assert "is closed" in ran.err
    assert (tales.archive / "202612/work.md").exists() is approved


def test_a_plan_that_changes_while_confirming_is_not_launched(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal = tales.proposal(tales.task())
    _while_confirming(
        monkeypatch,
        lambda: proposal.write_text(
            proposal.read_text(encoding="utf-8") + "Delete everything.\n",
            encoding="utf-8",
        ),
    )

    ran = tales.run(str(proposal))

    assert (ran.code, ran.prompts) == (1, [])
    assert "changed after you saw the summary" in ran.err


@pytest.mark.parametrize("cancel", [True, False])
def test_the_task_is_checked_again_before_each_attempt(
    tales: TaleWorld,
    monkeypatch: pytest.MonkeyPatch,
    process: LiveProcess,
    cancel: bool,
) -> None:
    """Joining the session fails, and meanwhile the task is canceled or taken."""
    bead, ref = tales.approved_tale(planner=tales.coders.planner())
    tried: list[str] = []

    def launch(prompt: str, **_options: Any) -> Any:
        tried.append(prompt)
        if cancel:
            tales.coders.beads.cancel(bead)
        else:
            tales.coders.beads.turn(bead, name="fast", **RUNNING, **process())
            tales.coders.index()
        raise RuntimeError("the session cannot be joined")

    monkeypatch.setattr("sase.agent.launch_cwd.launch_agents_from_cwd", launch)

    ran = tales.run(ref, "-y")

    assert len(tried) == 1
    assert "✓ Launched" not in ran.out
    if cancel:
        assert ran.code == 1
        assert "no coder was started" in ran.err
    else:
        assert ran.code == 0, ran.text
        assert "is already running as fast" in ran.out
