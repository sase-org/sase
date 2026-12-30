"""The restarts of ``tools/reboot_vm_proof``, and what should be true after each.

What should happen is written here from the promise that SASE makes to a person. It
is compared with the ledger of the scripted model, the processes, the workspaces and
the Git remote, and only then with what SASE says about itself.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
import time
from typing import Any

from _reboot_vm_guest import PASSWORD
from _reboot_vm_machine import Machine, ProofError, Terminal

type _Facts = dict[str, Any]

_NIGHT = 3 * 3600.0
_WORK = ["index", "unstaged", "untracked"]
_UNSETTLED = {"pending", "starting", "pausing"}


@dataclass
class Report:
    """Every check of one run, whether it passed or not."""

    run: str
    checks: list[dict[str, Any]] = field(default_factory=list)
    seen: dict[str, Any] = field(default_factory=dict)
    error: str | None = None

    def check(self, stage: str, what: str, passed: object, detail: object = "") -> None:
        self.checks.append(
            {
                "stage": stage,
                "what": what,
                "passed": bool(passed),
                "detail": str(detail),
            }
        )
        mark = "ok  " if passed else "FAIL"
        print(f"[{self.run}] {mark} {stage}: {what}", flush=True)
        if not passed and detail:
            print(f"[{self.run}]      {detail}", flush=True)

    @property
    def passed(self) -> bool:
        return self.error is None and all(check["passed"] for check in self.checks)


def _turn_of(facts: _Facts, name: str) -> dict[str, Any]:
    """Return the first turn of *name*. Its name grows once there is another one."""
    agents = facts["agents"]
    names = (name, f"{name}--0", f"{name}--plan")
    turn = next((agents[known] for known in names if known in agents), None)
    if turn is None:
        raise ProofError(f"there is no turn of {name} in {sorted(agents)}")
    return dict(turn)


class _After:
    """How things stand after a restart, next to how they stood before."""

    def __init__(
        self, report: Report, stage: str, before: _Facts, after: _Facts
    ) -> None:
        self._report = report
        self._stage = stage
        self.before = before
        self.after = after
        self._rows = {row["name"]: row for row in after["status"]["agents"]}
        self._new = Counter(name for _, name in after["turns"][len(before["turns"]) :])

    def check(self, what: str, passed: object, detail: object = "") -> None:
        self._report.check(self._stage, what, passed, detail)

    def status(self, name: str) -> str | None:
        row = self._rows.get(name)
        return None if row is None else row["status"]

    def turns(self, name: str) -> int:
        """Return how often the model was asked by *name* since then."""
        return self._new[name]

    def turn(self, name: str) -> dict[str, Any]:
        return _turn_of(self.after, name)

    def _told(self, *names: str) -> str:
        agents = self.after["agents"]
        return "; ".join(
            f"{name}: {self._rows.get(name)} turns={self.turns(name)} "
            f"{[turn for known, turn in agents.items() if known.startswith(name)]}"
            for name in names
        )

    # --- The rows of the promise --------------------------------------------

    def stays_down(
        self, what: str, name: str, *, status: tuple[str | None, ...]
    ) -> None:
        turn = self.turn(name)
        self.check(
            f"{what} stays stopped",
            not turn["alive"] and not self.turns(name) and self.status(name) in status,
            self._told(name),
        )

    def is_back(self, what: str, *names: str, ran: bool = False) -> None:
        """Check that agents that waited go on under the same name and place."""

        def came_back(name: str) -> bool:
            old, new = _turn_of(self.before, name), self.turn(name)
            goes_on = (
                self.turns(name) == 1 and new["done"] == "completed"
                if ran
                else new["alive"] and new["waiting"] and not self.turns(name)
            )
            return (
                self.status(name) == "back"
                and goes_on
                and new["turn"] == old["turn"]
                # Whoever waited without a workspace gets one when it starts.
                and (
                    new["workspace"] == old["workspace"] or ran and not old["workspace"]
                )
            )

        self.check(
            f"{what} starts by itself, with the same name and place",
            all(map(came_back, names)),
            self._told(*names),
        )

    def continues(self, what: str, *names: str) -> None:
        """Check that agents that worked have one new turn in the same workspace."""

        def goes_on(name: str) -> bool:
            old = _turn_of(self.before, name)
            new = self.after["agents"].get(f"{name}--1")
            return bool(
                new
                and new["alive"]
                and self.turns(f"{name}--1") == 1
                and self.turns(name) == 0
                and new["workspace"] == old["workspace"]
                and not self.turn(name)["alive"]
            )

        self.check(
            f"{what} continues once in its workspace",
            all(map(goes_on, names)),
            self._told(*names, *(f"{name}--1" for name in names)),
        )

    def is_paused(self, what: str, *names: str) -> None:
        self.check(
            f"{what} is paused, and one command continues it",
            all(
                self.status(name) == "paused"
                and self._rows[name]["command"] == f"sase reboot resume {name}"
                and self._rows[name]["save_state"] == "verified"
                and not self.turn(name)["alive"]
                and not self.turns(name)
                and not self.turns(f"{name}--1")
                for name in names
            ),
            self._told(*names),
        )

    def needs_you(
        self, what: str, name: str, *, status: tuple[str, ...] = ("needs_you",)
    ) -> None:
        self.check(
            f"{what} is listed as needing you",
            self.status(name) in status
            and not self.turn(name)["alive"]
            and not self.turns(name),
            self._told(name),
        )

    def keeps_work(self) -> None:
        turn = self.after["agents"].get("writer--1") or self.turn("writer")
        self.check("unsaved work is intact", turn["work"] == _WORK, turn["work"])

    def nobody_twice(self) -> None:
        """Check the whole ledger, from the first turn on."""
        twice = {
            name: count
            for name, count in Counter(name for _, name in self.after["turns"]).items()
            if count > 1
        }
        self.check("nobody asked the model twice", not twice, twice)


def _check_first_restart(
    report: Report, kind: str, before: _Facts, after: _Facts
) -> None:
    now = _After(report, f"after {kind}", before, after)
    epic = before["epic"]
    first, *others = (f"{epic}.{role}" for role in (1, 2, 3, "land"))
    planned = kind == "sase reboot"
    now.check(
        "the machine booted once",
        after["boot"] != before["boot"] and after["canceled_elsewhere"],
        after["boot"],
    )
    now.check(
        f"SASE calls it {'planned' if planned else 'unplanned'}",
        (after["status"]["kind"] == "planned") is planned,
        after["status"]["kind"],
    )
    now.stays_down("an agent that someone stopped", "stopped", status=(None, "stopped"))
    now.stays_down(
        "an agent whose bead was canceled meanwhile",
        "dropped",
        # The job that watches beads may have stopped it before anybody asked.
        status=("stopped", "unchanged"),
    )
    now.is_back("an agent that waits for another", "waiter")
    now.is_back("a phase that waits for the working one", *others)
    now.is_back("a timer that ran out meanwhile", "timer", ran=True)
    now.is_back("a queued agent", "queued", ran=True)
    if planned:
        now.continues("a working agent", "writer")
        now.continues("the working phase", first)
        now.check(
            "a committing agent finished first",
            after["commits"].count("fix: do the work") == 1
            and now.turn("finisher")["done"] == "completed"
            and not now.turns("finisher--1"),
            (after["commits"], now.turn("finisher")),
        )
    else:
        now.is_paused("a working agent", "writer")
        now.is_paused("the working phase", first)
        now.is_paused("a committing agent", "finisher")
        now.check(
            "nothing was committed meanwhile",
            "fix: do the work" not in after["commits"],
            after["commits"],
        )
    now.keeps_work()
    now.check(
        "a cut-off command is handed over once",
        now.status("builder--mon") == "back" and now.turns("builder--1") == 1,
        now._told("builder--mon", "builder--1"),
    )
    now.needs_you("a check that commits when it passes", "checker--mon")
    now.check(
        "an unknown check result starts and commits nothing",
        not now.turns("checker--1")
        and after["commits"].count("fix: do the work") == int(planned),
        after["commits"],
    )
    now.check(
        "an open question is unchanged",
        not now.turns("asker")
        and not now.turns("asker--1")
        and now.turn("asker")["done"] == _turn_of(before, "asker")["done"]
        and now.status("asker--gate") in {None, "unchanged"},
        now._told("asker", "asker--gate"),
    )
    now.needs_you("an agent without a workspace", "homey")
    now.nobody_twice()
    now.check("one summary was sent", len(after["summaries"]) == 1, after["summaries"])


# --- The runs ---------------------------------------------------------------


def _settle(machine: Machine, boot: str, *, seconds: float = 900) -> _Facts:
    """Wait until recovery is through, and nobody who can go on is still at it."""
    facts: _Facts = {}

    def is_settled() -> bool:
        facts.clear()
        facts.update(machine.guest("facts"))
        status = facts["status"]
        return bool(
            facts["boot"] != boot
            and status["scan_complete"]
            and status["agents"]
            and not any(row["status"] in _UNSETTLED for row in status["agents"])
            and facts["summaries"]
            and all(
                turn["waiting"]
                or turn["done"]
                or name.endswith("--mon")
                or _works(name)
                for name, turn in facts["agents"].items()
                if turn["alive"]
            )
        )

    def _works(name: str) -> bool:
        return any(turn[1] == name for turn in facts["turns"]) and name not in {
            "timer",
            "queued",
            "builder--1",
        }

    try:
        machine.wait_until(is_settled, "recovery to settle", seconds=seconds)
    except ProofError as error:
        print(f"[{machine.name}] {error}", flush=True)
    return dict(facts)


def _log_in(terminal: Terminal) -> None:
    terminal.expect("[y/N]")
    terminal.type("y\n")
    terminal.expect("password for tester")


def _order(machine: Machine, report: Report) -> None:
    """Restart with ``sase reboot``, as a person at a terminal."""
    terminal = machine.terminal("cd demo; sase reboot")
    try:
        _log_in(terminal)
        terminal.type(f"{PASSWORD}\n")
        terminal.expect("committing: finisher", seconds=300)
        report.check("sase reboot", "it waits for the commit", machine.is_on())
        machine.run("touch proof/pushed")
        terminal.expect("Reboot ordered", seconds=600)
        machine.wait_for_restart()
    finally:
        report.seen["terminal"] = terminal.shown()
        terminal.close()


def _plain_reboot(machine: Machine, _report: Report) -> None:
    try:
        machine.run("systemctl reboot", user="root", seconds=60)
    except ProofError:
        # The connection may end before the command does.
        pass
    machine.wait_for_restart()


def _cut_power(machine: Machine, _report: Report) -> None:
    machine.cut_power()


_WAYS: dict[str, tuple[str, Callable[[Machine, Report], None]]] = {
    "planned": ("sase reboot", _order),
    "plain": ("a plain reboot", _plain_reboot),
    "power-cut": ("a power cut", _cut_power),
}


def _prepare(machine: Machine) -> None:
    machine.boot()
    machine.guest("prepare-machine", user="root")
    machine.guest("prepare-sase")


def _restart_with_agents(machine: Machine, report: Report) -> None:
    kind, go_down = _WAYS[machine.name]
    before = machine.guest("stage", seconds=1800)
    report.seen["before"] = before
    print(f"[{machine.name}] an agent is in every state", flush=True)
    preview = machine.run("bash -lc 'cd demo; sase reboot -n'")
    report.seen["preview"] = preview
    go_down(machine, report)
    machine.ahead += _NIGHT
    machine.boot()
    machine.guest("let-everybody-start")
    after = _settle(machine, before["boot"])
    report.seen["after"] = after
    _check_first_restart(report, kind, before, after)
    if machine.name == "planned":
        return

    machine.run("bash -lc 'cd demo; sase reboot resume --all'")
    phase = f"{before['epic']}.1"
    names = ("writer", phase, "finisher")
    resumed: _Facts = {}

    def are_working() -> bool:
        resumed.clear()
        resumed.update(machine.guest("facts"))
        asked = {name for _, name in resumed["turns"]}
        return all(f"{name}--1" in asked for name in names)

    try:
        machine.wait_until(are_working, "the paused agents to continue", seconds=400)
    except ProofError as error:
        print(f"[{machine.name}] {error}", flush=True)
    report.seen["resumed"] = resumed
    now = _After(report, "after resume --all", before, resumed)
    now.continues("each paused agent", *names)
    now.keeps_work()
    now.nobody_twice()
    if machine.name != "plain":
        return

    # Within ten minutes of the recovery, nobody is started again by itself.
    _plain_reboot(machine, report)
    machine.boot()
    again = _settle(machine, resumed["boot"])
    report.seen["again"] = again
    now = _After(report, "after a second reboot", resumed, again)
    waiting = ["waiter", *(f"{before['epic']}.{role}" for role in (2, 3, "land"))]
    for name in (*waiting, *(f"{name}--1" for name in names)):
        now.needs_you(name, name, status=("needs_you", "paused"))
    now.keeps_work()
    now.nobody_twice()


def _password(machine: Machine, report: Report) -> None:
    """Give up while sudo asks for the password, which runs as root by then."""
    boot = machine.guest("facts")["boot"]
    for way, give_up in (
        ("Ctrl-C", lambda terminal: terminal.type("\x03")),
        ("two minutes without an answer", lambda _terminal: time.sleep(121)),
        ("wrong passwords", lambda terminal: _answer_wrongly(terminal)),
    ):
        stage = f"password: {way}"
        terminal = machine.terminal("bash --norc --noprofile")
        try:
            terminal.type("cd ~/demo; stty -a > ~/stty; clear; echo re''ady\n")
            terminal.expect("ready")
            terminal.type("sase reboot; echo left with $?.\n")
            _log_in(terminal)
            give_up(terminal)
            terminal.expect("left with ", seconds=60)
            time.sleep(1)
            sudo = machine.run("pgrep -x sudo || true").split()
            report.check(stage, "no sudo is left", not sudo, sudo)
            terminal.type("stty -a | cmp - ~/stty && echo same mo''des\n")
            try:
                terminal.expect("same modes", seconds=30)
                usable = True
            except ProofError:
                usable = False
            report.check(
                stage, "the terminal works as before", usable, terminal.shown()
            )
            report.seen[stage] = terminal.shown()
        finally:
            terminal.close()
    time.sleep(5)
    after = machine.guest("facts")
    report.check("password", "nothing restarted", after["boot"] == boot)
    report.check(
        "password", "no restart is on record", after["status"]["status"] == "no_history",
        after["status"],
    )  # fmt: skip


def _answer_wrongly(terminal: Terminal) -> None:
    for _ in range(3):
        terminal.type("wrong\n")
        time.sleep(5)


def _tui(machine: Machine, report: Report) -> None:
    """Call it off in the TUI while the real sudo waits for the order.

    Sudo still has the terminal open then. Each key is typed once, so one that sudo
    takes from the TUI is missed here.
    """
    # Otherwise sudo remembers the password that this terminal gave the last time.
    always_ask = "echo Defaults timestamp_timeout=0 > /etc/sudoers.d/always-ask"
    machine.run(always_ask, user="root")
    before = machine.guest("stage-workers")
    names = ("writer", "reader")
    terminal = machine.terminal(
        "cd demo; stty rows 40 cols 120; TERM=xterm-256color sase tui"
    )
    try:
        terminal.expect("reader", seconds=600)
        for key, typed in (("Esc", "\x1b"), ("Ctrl-C", "\x03"), ("q", "q")):
            stage = f"TUI: {key} while agents finish"
            _preview_in_tui(terminal)
            terminal.type("w")
            terminal.expect("10 minutes")
            terminal.type("1")
            _authenticate_in_tui(terminal)
            terminal.expect("Waiting for agents")
            # Let sudo settle, so that it would have the chance to take the key.
            time.sleep(5)
            sudo = machine.run("pgrep -x sudo || true").split()
            report.check(stage, "sudo waits for the order", sudo)
            _cancel_in_tui(terminal, typed, report, stage)
            _check_called_off(machine, report, stage, before)
            now = _After(report, stage, before, machine.guest("facts"))
            now.check(
                "nobody was paused",
                all(now.turn(name)["alive"] for name in names),
                now.after["agents"],
            )

        stage = "TUI: Esc while agents are paused"
        _preview_in_tui(terminal)
        terminal.type("y")
        _authenticate_in_tui(terminal)
        terminal.expect("of 2 saved")
        _cancel_in_tui(terminal, "\x1b", report, stage)
        _check_called_off(machine, report, stage, before)

        facts: _Facts = {}

        def is_through() -> bool:
            facts.clear()
            facts.update(machine.guest("facts"))
            return all(
                _turn_of(facts, name)["alive"]
                or any(turn[1] == f"{name}--1" for turn in facts["turns"])
                for name in names
            )

        machine.wait_until(is_through, "everybody to go on", seconds=400)
        now = _After(report, stage, before, facts)
        paused = [name for name in names if not now.turn(name)["alive"]]
        now.check("somebody was paused", paused, facts["agents"])
        now.continues("each paused agent", *paused)
        now.keeps_work()
        now.nobody_twice()
    finally:
        report.seen["terminal"] = terminal.shown()
        terminal.close()


def _preview_in_tui(terminal: Terminal) -> None:
    terminal.type("Q")
    terminal.expect("Reboot proof")
    terminal.type("4")
    terminal.expect("2 working")


def _authenticate_in_tui(terminal: Terminal) -> None:
    terminal.expect("password for tester")
    terminal.type(f"{PASSWORD}\n")


def _cancel_in_tui(terminal: Terminal, key: str, report: Report, stage: str) -> None:
    terminal.type(key)
    # The answer is immediate. Pauses under way are finished and undone after it,
    # which takes minutes where the processor is emulated.
    for what, text, seconds in (
        ("one key calls it off", "Calling off the restart", 30),
        ("the TUI says that it is over", "Reboot canceled", 600),
    ):
        try:
            terminal.expect(text, seconds=seconds)
        except ProofError:
            report.check(stage, what, False, terminal.shown()[-4000:])
            raise ProofError(f"the TUI never said {text!r}") from None
        report.check(stage, what, True)
    terminal.type("\x1b")
    # Two of these at once would be read as another key.
    time.sleep(2)


def _check_called_off(
    machine: Machine, report: Report, stage: str, before: _Facts
) -> None:
    sudo = machine.run("pgrep -x sudo || true").split()
    report.check(stage, "no sudo is left", not sudo, sudo)
    facts = machine.guest("facts")
    report.check(stage, "nothing restarted", facts["boot"] == before["boot"])
    report.check(
        stage, "the restart is on record as called off",
        facts["status"]["status"] in {"canceled", "canceling"}, facts["status"],
    )  # fmt: skip


RUNS: dict[str, Callable[[Machine, Report], None]] = {
    **dict.fromkeys(_WAYS, _restart_with_agents),
    "password": _password,
    "tui": _tui,
}


def run(machine: Machine) -> Report:
    report = Report(machine.name)
    try:
        _prepare(machine)
        RUNS[machine.name](machine, report)
    except Exception as error:  # noqa: BLE001 - the other runs still count.
        report.error = f"{type(error).__name__}: {error}"
        print(f"[{machine.name}] {report.error}", flush=True)
    return report
