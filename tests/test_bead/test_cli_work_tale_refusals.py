"""What stops ``sase bead work <tale>``, in order, before it writes anything."""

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


def test_a_plan_that_waits_for_approval(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    proposal = tales.proposal(tales.task())
    monkeypatch.setattr(
        "sase.bead.cli_work_tale_checks._pending_proposal", lambda _plan: "work"
    )

    refusal = tales.refused(str(proposal))

    assert "sase plan approve work" in refusal


def test_a_plan_without_a_bead(tales: TaleWorld) -> None:
    proposal = tales.proposal(None)

    assert f"sase plan approve {proposal}" in tales.refused(str(proposal))


def test_a_plan_for_a_phase_or_an_epic(tales: TaleWorld) -> None:
    epic, phase, *_rest = tales.coders.beads.epic()
    tales.coders.beads.publish()
    for bead, kind in ((epic, "plan"), (phase, "phase")):
        proposal = tales.proposal(bead, kind)

        refusal = tales.refused(str(proposal))

        assert f"names {bead}, which is no task bead but of type {kind}" in refusal
        assert f"sase plan approve {proposal}" in refusal


def test_a_bead_that_does_not_exist(tales: TaleWorld) -> None:
    proposal = tales.proposal("beads-99")

    assert "names bead beads-99, which proj does not have" in tales.refused(
        str(proposal)
    )


def test_a_bead_store_that_cannot_be_read(tales: TaleWorld) -> None:
    proposal = tales.proposal(tales.task())
    before = tales.state()
    tales.coders.beads.lose_store(tales.root)

    ran = tales.run(str(proposal), "-y")

    assert (ran.code, ran.prompts) == (1, [])
    assert "cannot be read" in ran.err
    assert tales.state() == before


def test_a_closed_bead(tales: TaleWorld) -> None:
    bead, ref = tales.approved_tale()
    tales.coders.beads.store.close([bead], reason="Done elsewhere")
    tales.coders.beads.publish()

    refusal = tales.refused(ref)

    assert "is closed" in refusal
    assert "Done elsewhere" in refusal
    assert f"sase bead open {bead}" in refusal


def test_a_requested_run(tales: TaleWorld, monkeypatch: pytest.MonkeyPatch) -> None:
    bead, ref = tales.approved_tale()
    monkeypatch.setattr("sase.bead.standing.is_run_request", lambda _issue: True)

    assert f"sase bead work {bead}" in tales.refused(ref)


def test_open_blockers_have_their_own_exit_code(tales: TaleWorld) -> None:
    bead, ref = tales.approved_tale()
    blocker = tales.coders.beads.task()
    tales.coders.beads.store.add_dependency(bead, blocker)
    tales.coders.beads.publish()

    assert blocker in tales.refused(ref, code=2)


def test_a_scheduler_managed_task(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    _bead, ref = tales.approved_tale()
    monkeypatch.setattr(
        "sase.bead.cli_work_task_eligibility.scheduler_managed", lambda _issue: True
    )

    assert "is managed by the scheduler" in tales.refused(ref)


def test_an_agent_that_may_work_on_the_task(
    tales: TaleWorld, process: LiveProcess
) -> None:
    """The assignee runs, but nothing says for which bead."""
    _bead, ref = tales.approved_tale("somebody")
    tales.coders.beads.turn(name="somebody", **RUNNING, **process())
    tales.coders.index()

    refusal = tales.refused(ref)

    assert "'somebody' is running and may work on" in refusal


def test_a_holder_that_the_takeover_rule_protects(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.bead_takeover import BeadTakeoverRefusedError

    _bead, ref = tales.approved_tale()

    def refuse(_project: str, _bead: str) -> None:
        raise BeadTakeoverRefusedError("somebody held it a minute ago")

    monkeypatch.setattr("sase.agent.bead_takeover.refuse_held_bead", refuse)

    assert "somebody held it a minute ago" in tales.refused(ref)


@pytest.mark.parametrize(
    ("action", "said"),
    [("reject", "already rejected"), ("feedback", "sent back for revision")],
)
def test_a_plan_that_was_not_accepted(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch, action: str, said: str
) -> None:
    proposal = tales.proposal(tales.task())
    entry: dict[str, Any] = {
        "state": "already_handled",
        "handled_action": action,
        "action_data": {"original_plan_file": str(proposal)},
    }
    monkeypatch.setattr(
        "sase.main.plan_pending_diagnosis.gate_history_for_plan",
        lambda _plan, **_options: [entry],
    )

    refusal = tales.refused(str(proposal))

    assert said in refusal


def test_the_first_reason_wins(tales: TaleWorld, process: LiveProcess) -> None:
    """A closed task is not reported as running, and a blocked one is not either."""
    bead, ref = tales.approved_tale("old")
    tales.coders.beads.turn(bead, name="old", **RUNNING, **process())
    tales.coders.index()
    blocker = tales.coders.beads.task()
    tales.coders.beads.store.add_dependency(bead, blocker)
    tales.coders.beads.publish()

    assert blocker in tales.refused(ref, code=2)

    tales.coders.beads.cancel(bead)
    tales.coders.beads.publish()

    assert "is closed" in tales.refused(ref)


def test_a_legend_or_epic_file_takes_its_old_route(
    tales: TaleWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.bead.cli_work_tale import find_tale

    for tier in ("epic", "legend"):
        assert find_tale(str(tales.coders.plan(name=tier, tier=tier))) is None
