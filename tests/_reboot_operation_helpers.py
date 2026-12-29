"""A planned restart whose person, clock and helper follow a script.

The store, the core, the pauses, the hold on launches and the rollback are real.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from typing import Any

from sase.core.agent_hold_facade import peek_active_agent_holds
from sase.core.machine_restart_facade import judge_before_restart
from sase.reboot.facts import JudgedTurn
from sase.reboot.helper import RebootHelperError
from sase.reboot.inventory import live_inventory
from sase.reboot.operation import _RebootDeps, run_reboot
from sase.reboot.operation_models import (
    Choice,
    Question,
    RebootResult,
    RebootUI,
    Stage,
    Step,
)
from sase.reboot.preview import display_rows
from sase.reboot.preview_models import LiveInventory, Preflight, RebootPreview
from sase.reboot.state import RebootState, Turn
from sase.reboot.store import RebootStore
from tests._reboot_helpers import Machine

type Hook = Callable[[], object]


class Helper:
    """A helper that reaches nothing. It says what the store held at the order."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.alive = True
        self.status: int | None = None
        self.orders = 0

    def wait_ready(self, cancelled: Callable[[], bool] | None = None) -> None:
        self.world.on_authentication()
        if cancelled is not None and cancelled():
            raise RebootHelperError("canceled")

    def is_alive(self) -> bool:
        return self.alive

    def order(self) -> None:
        self.orders += 1
        self.world.log.append(f"go:{self.world.record_state()}")
        self.world.on_order()
        if not self.alive:
            raise RebootHelperError("gone")

    def poll(self) -> int | None:
        return self.status

    def close(self) -> None:
        if self.alive:
            self.world.log.append(f"disarm:{self.world.record_state()}")
        self.alive = False


class World:
    """Everything that a restart asks for, and a log of what it did."""

    def __init__(self, machine: Machine) -> None:
        self.machine = machine
        self.log: list[str] = []
        self.steps: list[Step] = []
        self.questions: list[Question] = []
        self.answers: list[Choice | Callable[[Question], Choice]] = []
        self.interactive = True
        self.agrees = True
        self.is_canceled = False
        self.problems: tuple[str, ...] = ()
        self.helper = Helper(self)
        self.clock = 0.0
        self.others: list[JudgedTurn] = []
        """Agents besides those that the machine really has."""
        self.at: dict[float, Hook] = {}
        """What happens once the clock gets there."""
        self.on_stage: dict[Stage, Hook] = {}
        self.on_authentication: Hook = lambda: None
        self.on_order: Hook = lambda: None
        self.blind_looks = 0

    # --- The person ---------------------------------------------------------

    def show(self, preview: RebootPreview) -> None:
        self.log.append("show")

    def confirm(self, preview: RebootPreview) -> bool:
        assert self.interactive
        self.log.append("confirm")
        return self.agrees

    @contextmanager
    def authentication(self) -> Iterator[None]:
        self.log.append("terminal:sudo")
        try:
            yield
        finally:
            self.log.append("terminal:back")

    def progress(self, step: Step) -> None:
        self.steps.append(step)
        self.log.append(step.stage)
        if hook := self.on_stage.pop(step.stage, None):
            hook()

    def choose(self, question: Question, ended: Callable[[], bool]) -> Choice:
        assert self.interactive and not ended()
        self.questions.append(question)
        answer = self.answers.pop(0)
        return answer if isinstance(answer, Choice) else answer(question)

    def canceled(self) -> bool:
        return self.is_canceled

    def cancel(self) -> None:
        self.is_canceled = True

    def lose_helper(self) -> None:
        self.helper.alive = False

    # --- The machine --------------------------------------------------------

    def monotonic(self) -> float:
        return self.clock

    def sleep(self, seconds: float) -> None:
        self.clock += seconds
        self.machine.now += seconds
        for due in sorted(t for t in self.at if t <= self.clock):
            self.at.pop(due)()

    def check(self, store: RebootStore, *, restart_id: str | None = None) -> Preflight:
        self.log.append(f"check:{'ours' if restart_id else 'new'}")
        return Preflight(store.host, store.read(), self.problems)

    def inventory(self, state: RebootState) -> LiveInventory:
        if self.blind_looks:
            self.blind_looks -= 1
            return LiveInventory((), ("Cannot list local projects.",), True)
        real = live_inventory(state)
        return replace(real, turns=(*real.turns, *self.others))

    def preview(self, store: RebootStore) -> RebootPreview:
        turns = self.inventory(self.machine.state()).turns
        return RebootPreview(
            store.host, "a", self.problems, True, display_rows(turns), turns, True
        )

    def helpers(self) -> Helper:
        self.log.append("helper")
        return self.helper

    def run(self, ui: RebootUI | None = None, **options: Any) -> RebootResult:
        return run_reboot(
            ui or self,
            store=self.machine.store,
            deps=_RebootDeps(
                start_helper=self.helpers,
                preview=self.preview,
                check=self.check,
                inventory=self.inventory,
                monotonic=self.monotonic,
                sleep=self.sleep,
            ),
            **options,
        )

    # --- What there is to see -----------------------------------------------

    def record_state(self) -> str | None:
        state = self.machine.store.read()
        return state.record["state"] if state and state.record else None

    def stages(self) -> list[Stage]:
        """Every stage, without repeating one that goes on."""
        stages = [step.stage for step in self.steps]
        return [s for i, s in enumerate(stages) if i == 0 or stages[i - 1] != s]

    def holds(self) -> list[str]:
        return [
            h["armer"]["key"] for h in peek_active_agent_holds(now=self.machine.now)
        ]


def other(name: str, kind: str = "finishing", *, pid: int = 900) -> JudgedTurn:
    """Return an agent that a look can find, as the core judges it."""
    turn = Turn(f"/elsewhere/{name}", f"/elsewhere/{name}", "/p.sase", pid, "a:9")
    facts: dict[str, Any] = {
        "key": turn.turn_dir,
        "work": "agent",
        "remote": False,
        "liveness": "alive",
        "finished": False,
        "boot_id": "a",
        "stop_requested": False,
        "pause": "not_paused",
        "started": True,
        "start_saved": True,
        "own_workspace": kind != "risk",
        "bead_canceled": False,
        "turn_phase": "finalizing" if kind == "finishing" else "provider_running",
    }
    if kind == "waiting":
        facts["started"] = False
    (verdict,) = judge_before_restart([facts])
    expected = {
        "finishing": "finish_first",
        "risk": "needs_user",
        "working": "pause",
        "waiting": "keep_place",
    }
    assert verdict["verdict"] == expected[kind], verdict
    return JudgedTurn(turn, name, verdict)
