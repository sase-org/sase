"""One planned restart from the preview to the order, or back to where it began."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.reboot import recovery
from sase.reboot.helper import RebootHelperError
from sase.reboot.operation import run_reboot
from sase.reboot.operation_models import Choice, Outcome, RebootResult, Stage, Topic
from sase.reboot.owner import RebootOwned, own_reboot
from sase.reboot.preview_models import RebootPreview
from sase.reboot.recovery import RecoveryPass
from tests._reboot_operation_fixtures import (
    called_off,
    empty as empty,
    interrupt,
    reboots,
    start_fleet,
    untouched,
    work as work,
    world as world,
)
from tests._reboot_operation_helpers import World, other
from tests.test_reboot_successor import Paused


# --- The whole way ----------------------------------------------------------


def test_a_verified_pause_comes_before_the_only_order(
    work: Paused, world: World
) -> None:
    reboots(world)
    held: list[list[str]] = []
    world.on_stage[Stage.PAUSING] = lambda: held.append(world.holds())
    result = world.run()
    assert result.outcome is Outcome.RESTARTED and result.started
    assert result.rollback is None and not result.settled
    assert world.log == [
        "show",
        "confirm",
        "check:new",
        Stage.AUTHENTICATING,
        "terminal:sudo",
        "helper",
        "terminal:back",
        "check:new",
        Stage.PAUSING,
        Stage.SAVED,
        "check:ours",
        "go:rebooting",
        Stage.REBOOTING,
        "disarm:rebooting",
    ]
    assert world.helper.orders == 1
    record = world.machine.state().record
    assert record and held == [[f"reboot:{record['restart_id']}"]]
    row = work.row()
    assert row["state"] == "paused" and row["continue_agreed"]
    assert row["hold"]["work_saved"] and not work.txn.provider_calls
    saved = world.steps[-2]
    assert (saved.done, saved.total, saved.rows[0].name) == (1, 1, "acme--3")


def test_an_empty_machine_with_a_first_boot(empty: World) -> None:
    empty.machine.store.path.unlink()
    # The preview knows a first boot only in memory.
    preview = RebootPreview("athena", "a", (), True, inventory_complete=True)
    empty.preview = lambda store: preview  # type: ignore[method-assign]
    reboots(empty)
    assert empty.run().outcome is Outcome.RESTARTED
    assert empty.log.count("go:rebooting") == 1
    assert empty.stages() == [Stage.AUTHENTICATING, Stage.REBOOTING]


def test_several_agents_are_paused_side_by_side(
    empty: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    fleet = start_fleet(empty, tmp_path, monkeypatch, 3)
    together = threading.Barrier(3)
    fleet.on_stop = lambda pid: together.wait(timeout=30)
    reboots(empty)
    assert empty.run().outcome is Outcome.RESTARTED
    rows = empty.machine.rows()
    assert {row["state"] for row in rows.values()} == {"paused"} and len(rows) == 3
    assert sorted(fleet.stopped) == [501, 502, 503]
    assert [s.done for s in empty.steps if s.stage is Stage.SAVED] == [1, 2, 3]


# --- Nothing happens before the password ------------------------------------


def _wrong_password(world: World) -> None:
    def fail() -> None:
        raise RebootHelperError("Reboot authentication failed.")

    world.on_authentication = fail


@pytest.mark.parametrize(
    ("arrange", "options", "outcome"),
    [
        (lambda w: setattr(w, "problems", ("No.",)), {}, Outcome.REFUSED),
        (lambda w: setattr(w, "agrees", False), {}, Outcome.DECLINED),
        (lambda w: setattr(w, "interactive", False), {}, Outcome.DECLINED),
        (_wrong_password, {}, Outcome.FAILED),
        (_wrong_password, {"yes": True}, Outcome.FAILED),
        (lambda w: setattr(w, "on_authentication", w.cancel), {}, Outcome.CANCELED),
        (lambda w: setattr(w, "on_authentication", interrupt), {}, Outcome.CANCELED),
        (
            # The machine changed while the password was typed.
            lambda w: setattr(
                w, "on_authentication", lambda: setattr(w, "problems", ("No.",))
            ),
            {},
            Outcome.REFUSED,
        ),
        (lambda w: w.on_stage.update(authenticating=w.cancel), {}, Outcome.CANCELED),
    ],
)
def test_no_effects_without_a_password(
    work: Paused,
    world: World,
    arrange: Callable[[World], None],
    options: dict[str, Any],
    outcome: Outcome,
) -> None:
    arrange(world)
    before = work.machine.store.path.read_bytes()
    result = world.run(**options)
    assert result.outcome is outcome and not result.started and result.settled
    assert bool(result.problems) == (outcome is Outcome.REFUSED)
    assert work.machine.store.path.read_bytes() == before
    assert untouched(work) and world.holds() == [] and not world.helper.orders
    if "terminal:sudo" in world.log:
        assert "terminal:back" in world.log and not world.helper.alive
    else:
        assert "helper" not in world.log
    with own_reboot(work.machine.store) as owner:
        owner.check()


def test_agreed_preview_only_covers_what_was_shown(empty: World) -> None:
    empty.others = [other("shown", "risk")]
    preview = empty.preview(empty.machine.store)
    empty.others.extend([other("late", "risk"), other("queued", "waiting")])
    empty.answers = [Choice.CANCEL]
    result = empty.run(agreed_preview=preview)
    assert "show" not in empty.log and "confirm" not in empty.log
    (changed,) = [step for step in empty.steps if step.stage is Stage.CHANGED]
    assert [row.name for row in changed.rows] == ["late", "queued"]
    (question,) = empty.questions
    assert question.topic is Topic.RISKS
    assert [row.name for row in question.rows] == ["late"]
    called_off(empty, result)


def test_agreement_cannot_override_a_refusal(empty: World) -> None:
    preview = empty.preview(empty.machine.store)
    refused = replace(preview, problems=("Cannot reboot.",))
    assert empty.run(agreed_preview=refused).problems == refused.problems
    empty.problems = ("Now blocked.",)
    assert empty.run(agreed_preview=preview).problems == empty.problems
    assert "helper" not in empty.log


def test_yes_needs_no_person(work: Paused, world: World) -> None:
    world.interactive = False
    reboots(world)
    assert world.run(yes=True).outcome is Outcome.RESTARTED
    assert "show" in world.log and "confirm" not in world.log


@pytest.mark.parametrize("seconds", [-1.0, float("nan"), float("inf")])
def test_a_wait_is_a_length_of_time(empty: World, seconds: float) -> None:
    with pytest.raises(ValueError, match="wait_seconds"):
        run_reboot(empty, wait_seconds=seconds, store=empty.machine.store)


def test_only_one_restart_at_a_time(work: Paused, world: World) -> None:
    second = World(work.machine)
    results: list[RebootResult] = []
    passes: list[RecoveryPass] = []

    def meanwhile() -> None:
        results.append(second.run())
        passes.append(recovery.recover(work.machine.store, seconds=5))
        with pytest.raises(RebootOwned), own_reboot(work.machine.store):
            pytest.fail("two owners")

    world.on_stage[Stage.PAUSING] = meanwhile
    reboots(world)
    assert world.run().outcome is Outcome.RESTARTED
    assert results[0].outcome is Outcome.REFUSED and not results[0].started
    assert "helper" not in second.log
    assert passes == [RecoveryPass(planned=True)]
